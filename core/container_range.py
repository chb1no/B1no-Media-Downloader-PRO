"""HTTP Byte-Range & Container Index (fMP4 sidx / WebM Cues / Progressive MP4) parser.

Adapts Ghost Downloader 3's fast time-range probing approach using only Python stdlib:
reads the first 64 KiB (and moov/sidx/Cues index if needed), computes exact byte spans
for [start_sec .. end_sec], downloads only those byte ranges via HTTP Range requests,
and writes a valid standalone partial container file for instant local `-c copy` trimming.
"""
from __future__ import annotations

import math
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from struct import pack, unpack_from
from typing import Optional

HEAD_PROBE_SIZE = 64 << 10
MAX_MOOV_SIZE = 16 << 20
TOP_LEVEL_MP4_BOXES = frozenset({
    b"ftyp", b"styp", b"moov", b"moof", b"mdat",
    b"free", b"skip", b"wide", b"pdin", b"sidx", b"uuid",
})

try:
    import certifi
    _SSL_CTX: Optional[ssl.SSLContext] = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _SSL_CTX = None


@dataclass(slots=True, frozen=True)
class TrackTable:
    track_index: int
    handler_type: bytes
    timescale: int
    duration: int
    stsd_box: bytes
    sample_durations: tuple[int, ...]
    sample_cts_offsets: Optional[tuple[int, ...]]
    ctts_version: int
    sync_samples: Optional[frozenset[int]]
    sample_sizes: tuple[int, ...]
    sample_offsets: tuple[int, ...]
    chunk_sample_ranges: tuple[tuple[int, int, int], ...]


@dataclass(slots=True, frozen=True)
class ContainerIndex:
    format: str
    duration: float
    init_end: int
    entries: tuple[tuple[float, int, int], ...]
    tracks: tuple[TrackTable, ...] = ()


@dataclass(slots=True, frozen=True)
class SegmentRange:
    patched_header: bytes
    seg_start: int
    seg_end: int
    seg_start_time: float
    seg_duration: float


def find_moov_range(head: bytes, file_size: int) -> Optional[tuple[bytes, int, int]]:
    """Return header fetch plan as (prefix_bytes, offset, extra_len), or None."""
    if len(head) < 8:
        return None
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return _find_webm_index_range(head, file_size)
    if head[4:8] not in TOP_LEVEL_MP4_BOXES:
        return None

    ftyp_bytes = b""
    moov_span: Optional[tuple[int, int]] = None
    sidx_span: Optional[tuple[int, int]] = None
    mdat_end = 0
    total = file_size if file_size > 0 else len(head)

    pos = 0
    while pos + 8 <= len(head):
        size = unpack_from(">I", head, pos)[0]
        box_type = head[pos + 4:pos + 8]
        header_len = 8
        if size == 1:
            if pos + 16 > len(head):
                break
            size = unpack_from(">Q", head, pos + 8)[0]
            header_len = 16
        elif size == 0:
            size = total - pos
        if size < header_len:
            break

        box_end = pos + size
        if box_type == b"ftyp" and box_end <= len(head):
            ftyp_bytes = head[pos:box_end]
        elif box_type == b"moov":
            moov_span = (pos, size)
        elif box_type == b"sidx":
            sidx_span = (pos, size)
        elif box_type == b"mdat" and moov_span is None:
            mdat_end = box_end

        if box_end > len(head):
            break
        pos = box_end

    if moov_span is not None:
        moov_pos, moov_size = moov_span
        if sidx_span is not None:
            sidx_end = sidx_span[0] + sidx_span[1]
            if sidx_end <= len(head):
                return b"", 0, 0
            if sidx_end <= MAX_MOOV_SIZE and (file_size <= 0 or sidx_end <= file_size):
                return head, len(head), sidx_end - len(head)
            return None
        moov_end = moov_pos + moov_size
        if moov_end <= len(head):
            has_mvex = any(
                btype == b"mvex"
                for btype, _, _, _, _ in parse_box_list(head, moov_pos + 8, moov_end)
            )
            if has_mvex and (file_size <= 0 or len(head) < file_size):
                extra_len = min(65536, file_size - len(head)) if file_size > 0 else 65536
                return head, len(head), extra_len
            return b"", 0, 0
        if moov_size > MAX_MOOV_SIZE or (file_size > 0 and moov_end > file_size):
            return None
        if mdat_end == 0:
            return head, len(head), moov_end - len(head)
        return ftyp_bytes, moov_pos, moov_size

    if mdat_end > 0 and file_size > mdat_end:
        tail_len = file_size - mdat_end
        if tail_len <= MAX_MOOV_SIZE:
            return ftyp_bytes, mdat_end, tail_len

    return None


def parse_container_index(data: bytes) -> Optional[ContainerIndex]:
    """Parse fMP4 (sidx), WebM (Cues), or progressive MP4 (moov/stbl) index."""
    if len(data) < 8:
        return None

    if data[:4] == b"\x1a\x45\xdf\xa3":
        try:
            seg_data_off, duration, cues = _parse_webm_header(data)
        except ValueError:
            return None
        if not cues or duration <= 0:
            return None
        entries: list[tuple[float, int, int]] = []
        for i, (cue_time_ms, cue_pos) in enumerate(cues):
            abs_pos = seg_data_off + cue_pos
            next_pos = (seg_data_off + cues[i + 1][1]) if i + 1 < len(cues) else max(abs_pos, len(data))
            entries.append((cue_time_ms / 1000.0, abs_pos, max(0, next_pos - abs_pos)))
        init_end = entries[0][1] if entries else seg_data_off
        return ContainerIndex(format="webm", duration=duration, init_end=init_end, entries=tuple(entries))

    boxes = parse_mp4_boxes(data)
    moov_off, moov_size = boxes.get("moov", (0, 0))
    if not moov_size or moov_off + moov_size > len(data):
        return None

    sidx_off, sidx_size = boxes.get("sidx", (0, 0))
    if sidx_size and sidx_off + sidx_size <= len(data):
        try:
            references, first_offset = parse_sidx(data, sidx_off, sidx_size)
        except Exception:
            references, first_offset = [], 0
        if references:
            init_end = sidx_off + sidx_size + first_offset
            byte_pos = init_end
            time_sec = 0.0
            fmp4_entries: list[tuple[float, int, int]] = []
            for ref_dur, ref_size in references:
                fmp4_entries.append((time_sec, byte_pos, ref_size))
                time_sec += ref_dur
                byte_pos += ref_size
            if time_sec <= 0:
                return None
            return ContainerIndex(format="fmp4", duration=time_sec, init_end=init_end, entries=tuple(fmp4_entries))

    duration, tracks = _parse_progressive_moov(data, moov_off, moov_size)
    if duration <= 0 or not tracks:
        return None
    ftyp_off, ftyp_size = boxes.get("ftyp", (0, 0))
    init_end = (ftyp_size if ftyp_off == 0 else 0) + moov_size + 8
    return ContainerIndex(format="mp4", duration=duration, init_end=init_end, entries=(), tracks=tracks)


def build_segment_range(
    data: bytes,
    index: ContainerIndex,
    start_time: float,
    end_time: float,
    file_size: int = 0,
) -> Optional[SegmentRange]:
    """Compute exact byte-range and patched header for [start_time .. end_time]."""
    effective_end = index.duration if (end_time <= 0 or math.isinf(end_time)) else end_time
    if start_time < 0 or effective_end <= start_time:
        return None
    try:
        if index.format == "fmp4":
            return _build_mp4_segment_range(data, start_time, effective_end)
        if index.format == "webm":
            return _build_webm_segment_range(data, start_time, effective_end, file_size=file_size)
        if index.format == "mp4":
            return _build_progressive_segment_range(data, index, start_time, effective_end)
    except Exception:
        return None
    return None


def _build_mp4_segment_range(header_data: bytes, start_time: float, end_time: float) -> SegmentRange:
    boxes = parse_mp4_boxes(header_data)
    moov_off, moov_size = boxes.get("moov", (0, 0))
    sidx_off, sidx_size = boxes.get("sidx", (0, 0))
    if not sidx_size:
        raise ValueError("sidx box not found")

    references, first_offset = parse_sidx(header_data, sidx_off, sidx_size)
    data_start = sidx_off + sidx_size + first_offset
    seg_start, seg_end, seg_start_time, seg_duration = _build_byte_range(
        references, data_start, start_time, end_time
    )

    init_end = moov_off + moov_size
    patched = bytearray(header_data[:init_end])
    moov_data = header_data[moov_off:init_end]
    _patch_chunk_offsets(patched, moov_off, moov_data, 0, len(moov_data), init_end - seg_start)
    _patch_moov_duration(patched, moov_off, moov_data, seg_duration)
    return SegmentRange(bytes(patched), seg_start, seg_end, seg_start_time, seg_duration)


def _build_webm_segment_range(
    header_data: bytes, start_time: float, end_time: float, file_size: int = 0
) -> SegmentRange:
    seg_data_off, duration, cues = _parse_webm_header(header_data)
    if not cues:
        raise ValueError("WebM cues not found")

    start_ms = start_time * 1000.0
    end_ms = end_time * 1000.0

    seg_start = seg_data_off + cues[0][1]
    seg_start_time = cues[0][0] / 1000.0
    seg_end = seg_start
    seg_end_time = seg_start_time

    for i, (cue_time, cue_pos) in enumerate(cues):
        abs_pos = seg_data_off + cue_pos
        if cue_time <= start_ms:
            seg_start = abs_pos
            seg_start_time = cue_time / 1000.0
        if cue_time <= end_ms:
            if i + 1 < len(cues):
                seg_end = seg_data_off + cues[i + 1][1]
                seg_end_time = cues[i + 1][0] / 1000.0
            else:
                seg_end = file_size if file_size > abs_pos else 0
                seg_end_time = max(duration, cue_time / 1000.0)
        elif i > 0 and seg_end <= seg_start:
            seg_end = abs_pos
            seg_end_time = cue_time / 1000.0
            break

    if 0 < seg_end <= seg_start:
        seg_end = file_size if file_size > seg_start else 0

    init_header_size = seg_data_off + cues[0][1]
    patched_webm_hdr = _build_stripped_webm_header(header_data, init_header_size)
    seg_duration = (seg_end_time - seg_start_time) if seg_end_time > seg_start_time else 0.0
    return SegmentRange(patched_webm_hdr, seg_start, seg_end, seg_start_time, seg_duration)


def _build_stripped_webm_header(header_data: bytes, stop_pos: int) -> bytes:
    """Keep EBML + unknown-size Segment + Info/Tracks; drop SeekHead & Cues so FFmpeg won't seek past EOF."""
    limit = min(len(header_data), max(0, stop_pos))
    try:
        _, pos = _parse_ebml_elem_id(header_data, 0)
        ebml_size, pos = _parse_ebml_varint(header_data, pos)
        ebml_end = pos + ebml_size
        seg_id, pos = _parse_ebml_elem_id(header_data, ebml_end)
        if seg_id != EBML_ID_SEGMENT:
            return header_data[:limit]
        _, seg_body_start = _parse_ebml_varint(header_data, pos)

        kept = bytearray(header_data[:ebml_end])
        kept.extend(b"\x18\x53\x80\x67\x01\xff\xff\xff\xff\xff\xff\xff")

        cur = seg_body_start
        while cur < limit:
            eid, next_pos = _parse_ebml_elem_id(header_data, cur)
            esz, next_pos = _parse_ebml_varint(header_data, next_pos)
            elem_end = next_pos + esz
            if eid == EBML_ID_CLUSTER or elem_end > len(header_data):
                break
            if eid not in (EBML_ID_SEEK_HEAD, EBML_ID_CUES):
                kept.extend(header_data[cur:elem_end])
            cur = elem_end
        return bytes(kept) if len(kept) > ebml_end + 12 else header_data[:limit]
    except Exception:
        return header_data[:limit]


# ── MP4 box parsing ─────────────────────────────────────────────


def parse_box_list(data: bytes, start: int = 0, end: Optional[int] = None) -> list[tuple[bytes, int, int, int, int]]:
    if end is None:
        end = len(data)
    boxes: list[tuple[bytes, int, int, int, int]] = []
    pos = start
    while pos + 8 <= end:
        size = unpack_from(">I", data, pos)[0]
        box_type = data[pos + 4:pos + 8]
        header_len = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = unpack_from(">Q", data, pos + 8)[0]
            header_len = 16
        elif size == 0:
            size = end - pos
        if size < header_len or pos + size > end:
            break
        boxes.append((box_type, pos, size, pos + header_len, pos + size))
        pos += size
    return boxes


def parse_mp4_boxes(data: bytes) -> dict[str, tuple[int, int]]:
    boxes: dict[str, tuple[int, int]] = {}
    for box_type, pos, size, _, _ in parse_box_list(data):
        boxes[box_type.decode("ascii", errors="replace")] = (pos, size)
    return boxes


def _build_box(box_type: bytes, payload: bytes) -> bytes:
    return pack(">I4s", 8 + len(payload), box_type) + payload


def parse_sidx(data: bytes, offset: int, size: int) -> tuple[list[tuple[float, int]], int]:
    pos = offset + 8
    version = data[pos]
    pos += 4  # version + flags
    pos += 4  # reference_ID
    timescale = unpack_from(">I", data, pos)[0] or 1
    pos += 4

    if version == 0:
        first_offset = unpack_from(">I", data, pos + 4)[0]
        pos += 8
    else:
        first_offset = unpack_from(">Q", data, pos + 8)[0]
        pos += 16

    pos += 2  # reserved
    ref_count = unpack_from(">H", data, pos)[0]
    pos += 2

    refs: list[tuple[float, int]] = []
    end = min(len(data), offset + size)
    for _ in range(ref_count):
        if pos + 12 > end:
            break
        field1 = unpack_from(">I", data, pos)[0]
        ref_size = field1 & 0x7FFFFFFF
        sub_dur = unpack_from(">I", data, pos + 4)[0]
        pos += 12
        refs.append((sub_dur / timescale, ref_size))

    return refs, first_offset


def _build_byte_range(
    references: list[tuple[float, int]], header_size: int, start_time: float, end_time: float
) -> tuple[int, int, float, float]:
    byte_pos = header_size
    time_sec = 0.0
    seg_start = header_size
    seg_end = header_size
    seg_start_time = 0.0
    seg_end_time = 0.0
    found_start = False

    for duration, size in references:
        ref_end = time_sec + duration
        if not found_start and ref_end > start_time:
            seg_start = byte_pos
            seg_start_time = time_sec
            found_start = True
        byte_pos += size
        if ref_end >= end_time:
            seg_end = byte_pos
            seg_end_time = ref_end
            break
        if found_start:
            seg_end = byte_pos
            seg_end_time = ref_end
        time_sec = ref_end

    if seg_end <= seg_start:
        seg_end = byte_pos
        seg_end_time = max(seg_end_time, time_sec)

    return seg_start, seg_end, seg_start_time, max(0.0, seg_end_time - seg_start_time)


# ── Progressive MP4 (moov/stbl) parsing & patching ──────────────


def _parse_progressive_moov(data: bytes, moov_off: int, moov_size: int) -> tuple[float, tuple[TrackTable, ...]]:
    movie_duration = 0.0
    tracks: list[TrackTable] = []
    track_index = 0
    for box_type, _, _, body_start, box_end in parse_box_list(data, moov_off + 8, moov_off + moov_size):
        if box_type == b"mvhd":
            ver = data[body_start]
            if ver == 0 and body_start + 20 <= box_end:
                ts, dur = unpack_from(">II", data, body_start + 12)
                if ts > 0:
                    movie_duration = dur / ts
            elif ver == 1 and body_start + 32 <= box_end:
                ts = unpack_from(">I", data, body_start + 20)[0]
                dur = unpack_from(">Q", data, body_start + 24)[0]
                if ts > 0:
                    movie_duration = dur / ts
        elif box_type == b"trak":
            table = _parse_track_box(data, body_start, box_end, track_index)
            if table is not None:
                tracks.append(table)
            track_index += 1

    if movie_duration <= 0 and tracks:
        movie_duration = max((t.duration / t.timescale for t in tracks if t.timescale > 0), default=0.0)
    return movie_duration, tuple(tracks)


def _parse_track_box(data: bytes, start: int, end: int, track_index: int) -> Optional[TrackTable]:
    for box_type, _, _, body_start, box_end in parse_box_list(data, start, end):
        if box_type == b"mdia":
            timescale = 0
            duration = 0
            handler_type = b""
            stbl_span: Optional[tuple[int, int]] = None
            for sub_type, _, _, sub_start, sub_end in parse_box_list(data, body_start, box_end):
                if sub_type == b"mdhd":
                    timescale, duration = _parse_mdhd_box(data, sub_start, sub_end)
                elif sub_type == b"hdlr" and sub_start + 12 <= sub_end:
                    handler_type = data[sub_start + 8:sub_start + 12]
                elif sub_type == b"minf":
                    for m_type, _, _, m_start, m_end in parse_box_list(data, sub_start, sub_end):
                        if m_type == b"stbl":
                            stbl_span = (m_start, m_end)
            if timescale > 0 and stbl_span is not None:
                return _parse_stbl_box(data, stbl_span[0], stbl_span[1], track_index, handler_type, timescale, duration)
    return None


def _parse_mdhd_box(data: bytes, body_start: int, body_end: int) -> tuple[int, int]:
    if body_start + 4 > body_end:
        return 0, 0
    ver = data[body_start]
    if ver == 0 and body_start + 20 <= body_end:
        return unpack_from(">II", data, body_start + 12)
    if ver == 1 and body_start + 32 <= body_end:
        ts = unpack_from(">I", data, body_start + 20)[0]
        dur = unpack_from(">Q", data, body_start + 24)[0]
        return ts, dur
    return 0, 0


def _parse_stbl_box(
    data: bytes,
    body_start: int,
    body_end: int,
    track_index: int,
    handler_type: bytes,
    timescale: int,
    duration: int,
) -> Optional[TrackTable]:
    stsd_box = b""
    stts_entries: list[tuple[int, int]] = []
    ctts_entries: list[tuple[int, int]] = []
    ctts_version = 0
    has_ctts = False
    sync_samples: Optional[set[int]] = None
    stsc_entries: list[tuple[int, int, int]] = []
    default_sample_size = 0
    sample_count = 0
    sample_sizes_list: list[int] = []
    chunk_offsets: list[int] = []

    for box_type, box_pos, _, sub_start, sub_end in parse_box_list(data, body_start, body_end):
        if box_type == b"stsd":
            stsd_box = data[box_pos:sub_end]
        elif box_type == b"stts" and sub_start + 8 <= sub_end:
            cnt = unpack_from(">I", data, sub_start + 4)[0]
            pos = sub_start + 8
            for _ in range(cnt):
                if pos + 8 > sub_end:
                    break
                stts_entries.append(unpack_from(">II", data, pos))
                pos += 8
        elif box_type == b"ctts" and sub_start + 8 <= sub_end:
            has_ctts = True
            ctts_version = data[sub_start]
            cnt = unpack_from(">I", data, sub_start + 4)[0]
            pos = sub_start + 8
            fmt = ">Ii" if ctts_version == 1 else ">II"
            for _ in range(cnt):
                if pos + 8 > sub_end:
                    break
                ctts_entries.append(unpack_from(fmt, data, pos))
                pos += 8
        elif box_type == b"stss" and sub_start + 8 <= sub_end:
            cnt = unpack_from(">I", data, sub_start + 4)[0]
            pos = sub_start + 8
            sync_samples = set()
            for _ in range(cnt):
                if pos + 4 > sub_end:
                    break
                sync_samples.add(unpack_from(">I", data, pos)[0] - 1)
                pos += 4
        elif box_type == b"stsc" and sub_start + 8 <= sub_end:
            cnt = unpack_from(">I", data, sub_start + 4)[0]
            pos = sub_start + 8
            for _ in range(cnt):
                if pos + 12 > sub_end:
                    break
                stsc_entries.append(unpack_from(">III", data, pos))
                pos += 12
        elif box_type == b"stsz" and sub_start + 12 <= sub_end:
            default_sample_size = unpack_from(">I", data, sub_start + 4)[0]
            sample_count = unpack_from(">I", data, sub_start + 8)[0]
            if default_sample_size == 0:
                pos = sub_start + 12
                for _ in range(sample_count):
                    if pos + 4 > sub_end:
                        break
                    sample_sizes_list.append(unpack_from(">I", data, pos)[0])
                    pos += 4
        elif box_type == b"stco" and sub_start + 8 <= sub_end:
            cnt = unpack_from(">I", data, sub_start + 4)[0]
            pos = sub_start + 8
            for _ in range(cnt):
                if pos + 4 > sub_end:
                    break
                chunk_offsets.append(unpack_from(">I", data, pos)[0])
                pos += 4
        elif box_type == b"co64" and sub_start + 8 <= sub_end:
            cnt = unpack_from(">I", data, sub_start + 4)[0]
            pos = sub_start + 8
            for _ in range(cnt):
                if pos + 8 > sub_end:
                    break
                chunk_offsets.append(unpack_from(">Q", data, pos)[0])
                pos += 8

    if not stsd_box or not stts_entries or not stsc_entries or not chunk_offsets or sample_count <= 0:
        return None

    sample_sizes = (default_sample_size,) * sample_count if default_sample_size > 0 else tuple(sample_sizes_list)
    if len(sample_sizes) != sample_count:
        return None

    sample_durations: list[int] = []
    for sc, sd in stts_entries:
        sample_durations.extend([sd] * sc)
    if len(sample_durations) < sample_count:
        last_delta = sample_durations[-1] if sample_durations else 0
        sample_durations.extend([last_delta] * (sample_count - len(sample_durations)))
    elif len(sample_durations) > sample_count:
        del sample_durations[sample_count:]

    sample_cts: Optional[tuple[int, ...]] = None
    if has_ctts:
        cts_list: list[int] = []
        for sc, co in ctts_entries:
            cts_list.extend([co] * sc)
        if len(cts_list) < sample_count:
            cts_list.extend([0] * (sample_count - len(cts_list)))
        elif len(cts_list) > sample_count:
            del cts_list[sample_count:]
        sample_cts = tuple(cts_list)

    chunk_count = len(chunk_offsets)
    sample_offsets: list[int] = [0] * sample_count
    chunk_sample_ranges: list[tuple[int, int, int]] = []
    sample_idx = 0

    for idx, (first_chunk, samples_per_chunk, sdi) in enumerate(stsc_entries):
        next_first = stsc_entries[idx + 1][0] if idx + 1 < len(stsc_entries) else chunk_count + 1
        start_c = max(0, first_chunk - 1)
        end_c = min(chunk_count, next_first - 1)
        for chunk_idx in range(start_c, end_c):
            if sample_idx >= sample_count or samples_per_chunk <= 0:
                break
            c_start = sample_idx
            c_end = min(sample_count, sample_idx + samples_per_chunk)
            byte_off = chunk_offsets[chunk_idx]
            for s in range(c_start, c_end):
                sample_offsets[s] = byte_off
                byte_off += sample_sizes[s]
            chunk_sample_ranges.append((c_start, c_end, sdi))
            sample_idx = c_end

    if sample_idx == 0:
        return None
    if sample_idx < sample_count:
        sample_count = sample_idx
        sample_sizes = sample_sizes[:sample_count]
        sample_durations = sample_durations[:sample_count]
        sample_offsets = sample_offsets[:sample_count]
        if sample_cts is not None:
            sample_cts = sample_cts[:sample_count]

    return TrackTable(
        track_index=track_index,
        handler_type=handler_type,
        timescale=timescale,
        duration=duration,
        stsd_box=stsd_box,
        sample_durations=tuple(sample_durations),
        sample_cts_offsets=sample_cts,
        ctts_version=ctts_version,
        sync_samples=frozenset(sync_samples) if sync_samples is not None else None,
        sample_sizes=sample_sizes,
        sample_offsets=tuple(sample_offsets),
        chunk_sample_ranges=tuple(chunk_sample_ranges),
    )


def _find_track_sample_range(
    table: TrackTable, start_time: float, end_time: float, align_to_sync: bool
) -> tuple[int, int, float, float]:
    sample_count = len(table.sample_sizes)
    timescale = table.timescale
    start_ticks = start_time * timescale
    end_ticks = end_time * timescale

    dts = 0
    s0 = 0
    s0_ticks = 0
    s1 = sample_count
    s1_ticks = sum(table.sample_durations)

    for i, dur in enumerate(table.sample_durations):
        is_sync = table.sync_samples is None or i in table.sync_samples
        if dts <= start_ticks:
            if not align_to_sync or is_sync:
                s0 = i
                s0_ticks = dts
        if dts >= end_ticks and i > s0:
            s1 = i
            s1_ticks = dts
            break
        dts += dur

    if s1 <= s0:
        s1 = sample_count
        s1_ticks = sum(table.sample_durations)

    actual_start = s0_ticks / timescale
    actual_end = s1_ticks / timescale
    return s0, s1, actual_start, max(0.0, actual_end - actual_start)


def _build_progressive_segment_range(
    data: bytes, index: ContainerIndex, start_time: float, end_time: float
) -> Optional[SegmentRange]:
    if not index.tracks:
        return None

    primary = next((t for t in index.tracks if t.handler_type == b"vide"), index.tracks[0])
    p0, p1, seg_start_time, seg_duration = _find_track_sample_range(primary, start_time, end_time, align_to_sync=True)
    seg_end_time = seg_start_time + seg_duration

    track_slices: dict[int, tuple[TrackTable, int, int]] = {primary.track_index: (primary, p0, p1)}
    for track in index.tracks:
        if track.track_index == primary.track_index:
            continue
        t0, t1, _, _ = _find_track_sample_range(track, seg_start_time, seg_end_time, align_to_sync=False)
        track_slices[track.track_index] = (track, t0, t1)

    seg_start = min(t.sample_offsets[s0] for t, s0, _ in track_slices.values())
    seg_end = max(t.sample_offsets[s1 - 1] + t.sample_sizes[s1 - 1] for t, _, s1 in track_slices.values())
    if seg_end <= seg_start:
        return None

    boxes = parse_mp4_boxes(data)
    ftyp_off, ftyp_size = boxes.get("ftyp", (0, 0))
    ftyp_bytes = data[ftyp_off:ftyp_off + ftyp_size] if ftyp_size else b""
    moov_off, moov_size = boxes["moov"]

    dummy_moov = _build_patched_moov(data, moov_off, moov_size, track_slices, seg_duration, 0)
    new_mdat_start = len(ftyp_bytes) + len(dummy_moov) + 8
    delta = new_mdat_start - seg_start
    patched_moov = _build_patched_moov(data, moov_off, moov_size, track_slices, seg_duration, delta)

    mdat_payload = seg_end - seg_start
    mdat_box_size = 8 + mdat_payload if 8 + mdat_payload <= 0xFFFFFFFF else 0
    mdat_header = pack(">I4s", mdat_box_size, b"mdat")

    return SegmentRange(ftyp_bytes + patched_moov + mdat_header, seg_start, seg_end, seg_start_time, seg_duration)


def _build_patched_moov(
    data: bytes,
    moov_off: int,
    moov_size: int,
    track_slices: dict[int, tuple[TrackTable, int, int]],
    seg_duration: float,
    delta: int,
) -> bytes:
    movie_ts = 1000
    children: list[bytes] = []
    track_idx = 0
    for b_type, b_pos, _, body_start, b_end in parse_box_list(data, moov_off + 8, moov_off + moov_size):
        if b_type == b"mvhd":
            patched_mvhd, ts = _patch_mvhd_duration(data[b_pos:b_end], body_start - b_pos, seg_duration)
            if ts > 0:
                movie_ts = ts
            children.append(patched_mvhd)
        elif b_type == b"trak":
            if track_idx in track_slices:
                children.append(
                    _build_patched_trak(
                        data, body_start, b_end, track_slices[track_idx], seg_duration, movie_ts, delta
                    )
                )
            track_idx += 1
        elif b_type != b"mvex":
            children.append(data[b_pos:b_end])
    return _build_box(b"moov", b"".join(children))


def _build_patched_trak(
    data: bytes,
    start: int,
    end: int,
    track_slice: tuple[TrackTable, int, int],
    seg_duration: float,
    movie_ts: int,
    delta: int,
) -> bytes:
    children: list[bytes] = []
    for b_type, b_pos, _, body_start, b_end in parse_box_list(data, start, end):
        if b_type == b"tkhd":
            children.append(_patch_tkhd_duration(data[b_pos:b_end], body_start - b_pos, seg_duration, movie_ts))
        elif b_type == b"mdia":
            children.append(_build_patched_mdia(data, body_start, b_end, track_slice, seg_duration, delta))
        elif b_type != b"edts":
            children.append(data[b_pos:b_end])
    return _build_box(b"trak", b"".join(children))


def _build_patched_mdia(
    data: bytes,
    start: int,
    end: int,
    track_slice: tuple[TrackTable, int, int],
    seg_duration: float,
    delta: int,
) -> bytes:
    children: list[bytes] = []
    for b_type, b_pos, _, body_start, b_end in parse_box_list(data, start, end):
        if b_type == b"mdhd":
            children.append(_patch_mdhd_duration_box(data[b_pos:b_end], body_start - b_pos, seg_duration))
        elif b_type == b"minf":
            children.append(_build_patched_minf(data, body_start, b_end, track_slice, delta))
        else:
            children.append(data[b_pos:b_end])
    return _build_box(b"mdia", b"".join(children))


def _build_patched_minf(
    data: bytes, start: int, end: int, track_slice: tuple[TrackTable, int, int], delta: int
) -> bytes:
    table, s0, s1 = track_slice
    children: list[bytes] = []
    for b_type, b_pos, _, _, b_end in parse_box_list(data, start, end):
        if b_type == b"stbl":
            children.append(_build_patched_stbl(table, s0, s1, delta))
        else:
            children.append(data[b_pos:b_end])
    return _build_box(b"minf", b"".join(children))


def _to_run_length(values: Sequence[int]) -> list[tuple[int, int]]:
    if not values:
        return []
    entries: list[tuple[int, int]] = []
    prev = values[0]
    count = 1
    for v in values[1:]:
        if v == prev:
            count += 1
        else:
            entries.append((count, prev))
            prev = v
            count = 1
    entries.append((count, prev))
    return entries


def _build_patched_stbl(table: TrackTable, s0: int, s1: int, delta: int) -> bytes:
    children: list[bytes] = [table.stsd_box]

    stts_runs = _to_run_length(table.sample_durations[s0:s1])
    stts_payload = bytearray(pack(">II", 0, len(stts_runs)))
    for sc, sd in stts_runs:
        stts_payload.extend(pack(">II", sc, sd))
    children.append(_build_box(b"stts", bytes(stts_payload)))

    if table.sample_cts_offsets is not None:
        ctts_runs = _to_run_length(table.sample_cts_offsets[s0:s1])
        ctts_hdr = table.ctts_version << 24
        ctts_payload = bytearray(pack(">II", ctts_hdr, len(ctts_runs)))
        fmt = ">Ii" if table.ctts_version == 1 else ">II"
        for sc, co in ctts_runs:
            ctts_payload.extend(pack(fmt, sc, co))
        children.append(_build_box(b"ctts", bytes(ctts_payload)))

    if table.sync_samples is not None:
        sliced_sync = [s - s0 + 1 for s in sorted(table.sync_samples) if s0 <= s < s1]
        if not sliced_sync or sliced_sync[0] != 1:
            sliced_sync.insert(0, 1)
        stss_payload = bytearray(pack(">II", 0, len(sliced_sync)))
        for s in sliced_sync:
            stss_payload.extend(pack(">I", s))
        children.append(_build_box(b"stss", bytes(stss_payload)))

    sliced_chunks: list[tuple[int, int, int]] = []
    for c_start, c_end, sdi in table.chunk_sample_ranges:
        if c_end <= s0:
            continue
        if c_start >= s1:
            break
        sub_s = max(s0, c_start)
        sub_e = min(s1, c_end)
        c_off = max(0, table.sample_offsets[sub_s] + delta)
        sliced_chunks.append((sub_e - sub_s, sdi, c_off))

    stsc_entries: list[tuple[int, int, int]] = []
    for idx, (spc, sdi, _) in enumerate(sliced_chunks):
        if not stsc_entries or stsc_entries[-1][1] != spc or stsc_entries[-1][2] != sdi:
            stsc_entries.append((idx + 1, spc, sdi))
    stsc_payload = bytearray(pack(">II", 0, len(stsc_entries)))
    for fc, spc, sdi in stsc_entries:
        stsc_payload.extend(pack(">III", fc, spc, sdi))
    children.append(_build_box(b"stsc", bytes(stsc_payload)))

    sliced_sizes = table.sample_sizes[s0:s1]
    stsz_payload = bytearray(pack(">III", 0, 0, len(sliced_sizes)))
    for sz in sliced_sizes:
        stsz_payload.extend(pack(">I", sz))
    children.append(_build_box(b"stsz", bytes(stsz_payload)))

    use_co64 = any(off > 0xFFFFFFFF for _, _, off in sliced_chunks)
    if use_co64:
        co64_payload = bytearray(pack(">II", 0, len(sliced_chunks)))
        for _, _, off in sliced_chunks:
            co64_payload.extend(pack(">Q", off))
        children.append(_build_box(b"co64", bytes(co64_payload)))
    else:
        stco_payload = bytearray(pack(">II", 0, len(sliced_chunks)))
        for _, _, off in sliced_chunks:
            stco_payload.extend(pack(">I", off))
        children.append(_build_box(b"stco", bytes(stco_payload)))

    return _build_box(b"stbl", b"".join(children))


def _patch_mvhd_duration(raw_box: bytes, body_start: int, seg_duration: float) -> tuple[bytes, int]:
    patched = bytearray(raw_box)
    ver = patched[body_start]
    if ver == 0 and body_start + 20 <= len(patched):
        ts = unpack_from(">I", patched, body_start + 12)[0]
        patched[body_start + 16:body_start + 20] = pack(">I", int(seg_duration * ts))
        return bytes(patched), ts
    if ver == 1 and body_start + 32 <= len(patched):
        ts = unpack_from(">I", patched, body_start + 20)[0]
        patched[body_start + 24:body_start + 32] = pack(">Q", int(seg_duration * ts))
        return bytes(patched), ts
    return bytes(patched), 0


def _patch_tkhd_duration(raw_box: bytes, body_start: int, seg_duration: float, movie_ts: int) -> bytes:
    patched = bytearray(raw_box)
    ver = patched[body_start]
    new_dur = int(seg_duration * movie_ts)
    if ver == 0 and body_start + 24 <= len(patched):
        patched[body_start + 20:body_start + 24] = pack(">I", new_dur)
    elif ver == 1 and body_start + 36 <= len(patched):
        patched[body_start + 28:body_start + 36] = pack(">Q", new_dur)
    return bytes(patched)


def _patch_mdhd_duration_box(raw_box: bytes, body_start: int, seg_duration: float) -> bytes:
    patched = bytearray(raw_box)
    ver = patched[body_start]
    if ver == 0 and body_start + 20 <= len(patched):
        ts = unpack_from(">I", patched, body_start + 12)[0]
        patched[body_start + 16:body_start + 20] = pack(">I", int(seg_duration * ts))
    elif ver == 1 and body_start + 32 <= len(patched):
        ts = unpack_from(">I", patched, body_start + 20)[0]
        patched[body_start + 24:body_start + 32] = pack(">Q", int(seg_duration * ts))
    return bytes(patched)


def _patch_moov_duration(header: bytearray, moov_off: int, moov_data: bytes, seg_duration: float) -> None:
    movie_ts = 0
    pos = 8
    end = len(moov_data)
    while pos + 8 <= end:
        size = unpack_from(">I", moov_data, pos)[0]
        box_type = moov_data[pos + 4:pos + 8]
        if size < 8 or pos + size > end:
            break
        if box_type == b"mvhd":
            ver = moov_data[pos + 8]
            movie_ts = unpack_from(">I", moov_data, pos + (20 if ver == 0 else 28))[0]
            new_dur = int(seg_duration * movie_ts) + movie_ts
            if ver == 0:
                abs_off = moov_off + pos + 24
                header[abs_off:abs_off + 4] = pack(">I", new_dur)
            else:
                abs_off = moov_off + pos + 32
                header[abs_off:abs_off + 8] = pack(">q", new_dur)
            break
        pos += size

    if not movie_ts:
        return

    pos = 8
    while pos + 8 <= end:
        size = unpack_from(">I", moov_data, pos)[0]
        box_type = moov_data[pos + 4:pos + 8]
        if size < 8 or pos + size > end:
            break
        if box_type == b"trak":
            _patch_track_duration(header, moov_off, moov_data, pos + 8, pos + size, seg_duration, movie_ts)
        pos += size


def _patch_track_duration(
    header: bytearray, moov_off: int, data: bytes, start: int, end: int, seg_duration: float, movie_ts: int
) -> None:
    pos = start
    while pos + 8 <= end:
        size = unpack_from(">I", data, pos)[0]
        box_type = data[pos + 4:pos + 8]
        if size < 8 or pos + size > end:
            break
        if box_type == b"tkhd":
            ver = data[pos + 8]
            new_dur = int(seg_duration * movie_ts) + movie_ts
            if ver == 0:
                abs_off = moov_off + pos + 28
                header[abs_off:abs_off + 4] = pack(">I", new_dur)
            else:
                abs_off = moov_off + pos + 36
                header[abs_off:abs_off + 8] = pack(">q", new_dur)
        elif box_type == b"mdia":
            _patch_mdhd_duration(header, moov_off, data, pos + 8, pos + size, seg_duration)
        pos += size


def _patch_mdhd_duration(
    header: bytearray, moov_off: int, data: bytes, start: int, end: int, seg_duration: float
) -> None:
    pos = start
    while pos + 8 <= end:
        size = unpack_from(">I", data, pos)[0]
        box_type = data[pos + 4:pos + 8]
        if size < 8 or pos + size > end:
            break
        if box_type == b"mdhd":
            ver = data[pos + 8]
            if ver == 0:
                ts = unpack_from(">I", data, pos + 20)[0]
                new_dur = int(seg_duration * ts) + ts
                abs_off = moov_off + pos + 24
                header[abs_off:abs_off + 4] = pack(">I", new_dur)
            else:
                ts = unpack_from(">I", data, pos + 28)[0]
                new_dur = int(seg_duration * ts) + ts
                abs_off = moov_off + pos + 32
                header[abs_off:abs_off + 8] = pack(">q", new_dur)
            break
        pos += size


def _patch_chunk_offsets(
    header: bytearray, base_off: int, data: bytes, start: int, end: int, delta: int
) -> None:
    container_boxes = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}
    pos = start
    while pos + 8 <= end:
        size = unpack_from(">I", data, pos)[0]
        box_type = data[pos + 4:pos + 8]
        if size < 8 or pos + size > end:
            break
        if box_type in container_boxes:
            _patch_chunk_offsets(header, base_off, data, pos + 8, pos + size, delta)
        elif box_type == b"stco":
            _patch_offset_entries(header, base_off + pos, data, pos, size, delta, 4)
        elif box_type == b"co64":
            _patch_offset_entries(header, base_off + pos, data, pos, size, delta, 8)
        pos += size


def _patch_offset_entries(
    header: bytearray, abs_off: int, data: bytes, pos: int, size: int, delta: int, entry_size: int
) -> None:
    box_hdr = 12
    entry_count = unpack_from(">I", data, pos + box_hdr)[0]
    entries_start = pos + box_hdr + 4
    fmt = ">I" if entry_size == 4 else ">q"
    for i in range(entry_count):
        off = entries_start + i * entry_size
        if off + entry_size > pos + size:
            break
        val = unpack_from(fmt, data, off)[0] + delta
        if entry_size == 4:
            val &= 0xFFFFFFFF
        write_off = abs_off + (off - pos)
        header[write_off:write_off + entry_size] = pack(fmt, val)


# ── WebM / EBML parsing ─────────────────────────────────────────


def _parse_ebml_varint(data: bytes, pos: int) -> tuple[int, int]:
    if pos >= len(data):
        raise ValueError("unexpected end of EBML data")
    first = data[pos]
    if first == 0:
        raise ValueError("invalid EBML varint")
    length = 1
    mask = 0x80
    while length <= 8 and not (first & mask):
        length += 1
        mask >>= 1
    value = first & (mask - 1)
    for i in range(1, length):
        if pos + i >= len(data):
            raise ValueError("unexpected end of EBML data")
        value = (value << 8) | data[pos + i]
    return value, pos + length


def _parse_ebml_elem_id(data: bytes, pos: int) -> tuple[int, int]:
    if pos >= len(data):
        raise ValueError("unexpected end of EBML data")
    first = data[pos]
    if first == 0:
        raise ValueError("invalid EBML element ID")
    length = 1
    mask = 0x80
    while length <= 4 and not (first & mask):
        length += 1
        mask >>= 1
    value = 0
    for i in range(length):
        if pos + i >= len(data):
            raise ValueError("unexpected end of EBML data")
        value = (value << 8) | data[pos + i]
    return value, pos + length


def _parse_ebml_uint(data: bytes, pos: int, size: int) -> int:
    value = 0
    for i in range(size):
        value = (value << 8) | data[pos + i]
    return value


def _parse_ebml_float(data: bytes, pos: int, size: int) -> float:
    if size == 4:
        return unpack_from(">f", data, pos)[0]
    if size == 8:
        return unpack_from(">d", data, pos)[0]
    return 0.0


EBML_ID_SEGMENT = 0x18538067
EBML_ID_SEEK_HEAD = 0x114D9B74
EBML_ID_INFO = 0x1549A966
EBML_ID_TIMESTAMP_SCALE = 0x2AD7B1
EBML_ID_DURATION = 0x4489
EBML_ID_CUES = 0x1C53BB6B
EBML_ID_CLUSTER = 0x1F43B675
EBML_ID_CUE_POINT = 0xBB
EBML_ID_CUE_TIME = 0xB3
EBML_ID_CUE_TRACK_POSITIONS = 0xB7
EBML_ID_CUE_CLUSTER_POSITION = 0xF1

EBML_MASTER_IDS = {EBML_ID_SEGMENT, EBML_ID_CUES, EBML_ID_CUE_POINT, EBML_ID_CUE_TRACK_POSITIONS}


def _find_webm_index_range(head: bytes, file_size: int) -> Optional[tuple[bytes, int, int]]:
    try:
        _, pos = _parse_ebml_elem_id(head, 0)
        ebml_size, pos = _parse_ebml_varint(head, pos)
        pos += ebml_size
        seg_id, pos = _parse_ebml_elem_id(head, pos)
        if seg_id != EBML_ID_SEGMENT:
            return None
        _, pos = _parse_ebml_varint(head, pos)
    except ValueError:
        return None

    while pos < len(head):
        try:
            elem_id, next_pos = _parse_ebml_elem_id(head, pos)
            elem_size, next_pos = _parse_ebml_varint(head, next_pos)
        except ValueError:
            if file_size <= 0 or len(head) < file_size:
                extra_len = min(65536, file_size - len(head)) if file_size > 0 else 65536
                return head, len(head), extra_len
            return None
        elem_end = next_pos + elem_size
        if elem_id == EBML_ID_CUES:
            if elem_end <= len(head):
                return b"", 0, 0
            if elem_end <= MAX_MOOV_SIZE and (file_size <= 0 or elem_end <= file_size):
                return head, len(head), elem_end - len(head)
            return None
        if elem_id == EBML_ID_CLUSTER:
            return None
        if elem_end > len(head):
            if elem_end <= MAX_MOOV_SIZE and (file_size <= 0 or elem_end <= file_size):
                return head, len(head), elem_end - len(head)
            return None
        pos = elem_end
    return None


def _parse_webm_info_duration(data: bytes, start: int, end: int) -> float:
    timestamp_scale = 1_000_000
    raw_duration = 0.0
    pos = start
    while pos < end:
        try:
            elem_id, next_pos = _parse_ebml_elem_id(data, pos)
            elem_size, next_pos = _parse_ebml_varint(data, next_pos)
        except ValueError:
            break
        if next_pos + elem_size > end:
            break
        if elem_id == EBML_ID_TIMESTAMP_SCALE:
            timestamp_scale = _parse_ebml_uint(data, next_pos, elem_size) or 1_000_000
        elif elem_id == EBML_ID_DURATION:
            raw_duration = _parse_ebml_float(data, next_pos, elem_size)
        pos = next_pos + elem_size
    return raw_duration * timestamp_scale / 1_000_000_000 if raw_duration > 0 else 0.0


def _parse_webm_header(data: bytes) -> tuple[int, float, list[tuple[int, int]]]:
    pos = 0
    _, pos = _parse_ebml_elem_id(data, pos)
    elem_size, pos = _parse_ebml_varint(data, pos)
    pos += elem_size

    elem_id, pos = _parse_ebml_elem_id(data, pos)
    if elem_id != EBML_ID_SEGMENT:
        raise ValueError("expected Segment element")
    _, pos = _parse_ebml_varint(data, pos)
    seg_data_off = pos

    duration = 0.0
    cues: list[tuple[int, int]] = []
    limit = len(data)
    while pos < limit:
        try:
            elem_id, next_pos = _parse_ebml_elem_id(data, pos)
            elem_size, next_pos = _parse_ebml_varint(data, next_pos)
        except ValueError:
            break
        if elem_id == EBML_ID_INFO:
            if next_pos + elem_size > limit:
                raise ValueError("truncated WebM Info element")
            duration = _parse_webm_info_duration(data, next_pos, next_pos + elem_size)
            pos = next_pos + elem_size
        elif elem_id == EBML_ID_CUES:
            if next_pos + elem_size > limit:
                raise ValueError("truncated WebM Cues element")
            cues = _parse_cues_element(data, next_pos, next_pos + elem_size)
            break
        elif elem_id == EBML_ID_CLUSTER:
            break
        elif elem_id in EBML_MASTER_IDS:
            pos = next_pos
        else:
            pos = next_pos + elem_size

    if duration <= 0 and cues:
        duration = cues[-1][0] / 1000.0
    return seg_data_off, duration, cues


def _parse_cues_element(data: bytes, start: int, end: int) -> list[tuple[int, int]]:
    cues: list[tuple[int, int]] = []
    pos = start
    while pos < end:
        elem_id, next_pos = _parse_ebml_elem_id(data, pos)
        elem_size, next_pos = _parse_ebml_varint(data, next_pos)
        if next_pos + elem_size > end:
            raise ValueError("truncated WebM CuePoint element")
        if elem_id == EBML_ID_CUE_POINT:
            cue_time, cue_pos = _parse_cue_point(data, next_pos, next_pos + elem_size)
            if cue_time >= 0 and cue_pos >= 0:
                cues.append((cue_time, cue_pos))
        pos = next_pos + elem_size
    return cues


def _parse_cue_point(data: bytes, start: int, end: int) -> tuple[int, int]:
    cue_time = -1
    cluster_pos = -1
    pos = start
    while pos < end:
        try:
            elem_id, next_pos = _parse_ebml_elem_id(data, pos)
            elem_size, next_pos = _parse_ebml_varint(data, next_pos)
        except ValueError:
            break
        if elem_id == EBML_ID_CUE_TIME:
            cue_time = _parse_ebml_uint(data, next_pos, elem_size)
        elif elem_id == EBML_ID_CUE_TRACK_POSITIONS:
            cluster_pos = _parse_cue_track_positions(data, next_pos, next_pos + elem_size)
        pos = next_pos + elem_size
    return cue_time, cluster_pos


def _parse_cue_track_positions(data: bytes, start: int, end: int) -> int:
    pos = start
    while pos < end:
        try:
            elem_id, next_pos = _parse_ebml_elem_id(data, pos)
            elem_size, next_pos = _parse_ebml_varint(data, next_pos)
        except ValueError:
            break
        if elem_id == EBML_ID_CUE_CLUSTER_POSITION:
            return _parse_ebml_uint(data, next_pos, elem_size)
        pos = next_pos + elem_size
    return -1


# ── HTTP Range probing & segment download ────────────────────────


class RangeHttpAuthError(RuntimeError):
    """Raised when remote HTTP server rejects a byte-range URL (401/403/410, e.g. expired cache URL)."""

    def __init__(self, status: int, detail: str = "") -> None:
        super().__init__(detail or f"HTTP {status}")
        self.status = int(status)


def _open_range_url(
    req: urllib.request.Request,
    proxy: Optional[str] = None,
    timeout: float = 20.0,
):
    handlers: list[urllib.request.BaseHandler] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    if _SSL_CTX is not None:
        handlers.append(urllib.request.HTTPSHandler(context=_SSL_CTX))
    if handlers:
        opener = urllib.request.build_opener(*handlers)
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _build_range_headers(headers: Optional[dict[str, str]], start: int, end: Optional[int]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for k, v in (headers or {}).items():
        if k.lower() not in ("range", "accept-encoding"):
            merged[k] = v
    if "User-Agent" not in merged and "user-agent" not in merged:
        merged["User-Agent"] = "Mozilla/5.0"
    merged["Accept-Encoding"] = "identity"
    merged["Range"] = f"bytes={start}-" if end is None else f"bytes={start}-{end}"
    return merged


def _parse_content_range_total(header_val: str) -> int:
    if "/" not in header_val:
        return 0
    total_str = header_val.split("/", 1)[1].strip()
    if total_str.isdigit():
        return int(total_str)
    return 0


def fetch_http_range(
    url: str,
    headers: Optional[dict[str, str]],
    start: int,
    end: Optional[int],
    timeout: float = 20.0,
    proxy: Optional[str] = None,
) -> tuple[bytes, int, bool]:
    """Fetch [start..end] inclusive via HTTP Range. Returns (data, total_size, is_partial)."""
    req_headers = _build_range_headers(headers, start, end)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with _open_range_url(req, proxy=proxy, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            cr = resp.headers.get("Content-Range", "")
            total_size = _parse_content_range_total(cr)
            if total_size <= 0:
                cl = resp.headers.get("Content-Length", "")
                if cl.isdigit() and status == 200:
                    total_size = int(cl)
            is_partial = status == 206 or bool(cr)
            if not is_partial and total_size > MAX_MOOV_SIZE:
                return b"", total_size, False
            max_read = (end - start + 1) if end is not None else MAX_MOOV_SIZE
            data = resp.read(max_read)
            return data, total_size, is_partial
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 410):
            raise RangeHttpAuthError(exc.code, f"HTTP Error {exc.code}: {exc.reason}") from exc
        raise


def probe_remote_segment(
    url: str,
    headers: Optional[dict[str, str]],
    start_sec: float,
    end_sec: float,
    known_size: int = 0,
    timeout: float = 20.0,
    proxy: Optional[str] = None,
) -> Optional[tuple[SegmentRange, int]]:
    """Probe remote container index (up to 3 box rounds) and build SegmentRange if supported."""
    if not url.lower().startswith(("http://", "https://")):
        return None
    try:
        head, total_size, is_partial = fetch_http_range(
            url, headers, 0, HEAD_PROBE_SIZE - 1, timeout=timeout, proxy=proxy
        )
    except RangeHttpAuthError:
        raise
    except Exception:
        return None

    if not head:
        return None
    if not is_partial and total_size > len(head):
        return None

    effective_size = total_size or known_size or 0
    index_data = head
    for _ in range(3):
        plan = find_moov_range(index_data, effective_size)
        if plan is None:
            return None
        prefix, offset, extra_len = plan
        if extra_len <= 0:
            break
        if extra_len > MAX_MOOV_SIZE or offset < 0:
            return None
        try:
            extra, size2, _ = fetch_http_range(
                url, headers, offset, offset + extra_len - 1, timeout=timeout, proxy=proxy
            )
        except RangeHttpAuthError:
            raise
        except Exception:
            return None
        if not extra:
            return None
        if size2 > 0 and effective_size <= 0:
            effective_size = size2
        index_data = prefix + extra

    index = parse_container_index(index_data)
    if index is None:
        return None

    seg_range = build_segment_range(index_data, index, start_sec, end_sec, file_size=effective_size)
    if seg_range is None:
        return None
    return seg_range, effective_size


def _download_segment_single(
    url: str,
    headers: Optional[dict[str, str]],
    seg_range: SegmentRange,
    out_path: Path,
    on_progress: Optional[Callable[[int, int, float], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    is_paused: Optional[Callable[[], bool]] = None,
    chunk_size: int = 524288,
    timeout: float = 20.0,
    proxy: Optional[str] = None,
) -> bool:
    """Single-connection fallback for <=512 KiB or unknown-end segments."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    has_end = seg_range.seg_end > seg_range.seg_start
    total_body = (seg_range.seg_end - seg_range.seg_start) if has_end else 0

    with open(out_path, "wb") as fh:
        fh.write(seg_range.patched_header)

        written = 0
        t0 = time.monotonic()
        retries = 0
        max_retries = 3

        while not has_end or written < total_body:
            if is_cancelled and is_cancelled():
                raise InterruptedError("cancelled")
            while is_paused and is_paused():
                if is_cancelled and is_cancelled():
                    raise InterruptedError("cancelled")
                time.sleep(0.15)

            req_start = seg_range.seg_start + written
            req_end = (seg_range.seg_end - 1) if has_end else None
            req_headers = _build_range_headers(headers, req_start, req_end)
            req = urllib.request.Request(url, headers=req_headers, method="GET")

            try:
                with _open_range_url(req, proxy=proxy, timeout=timeout) as resp:
                    status = getattr(resp, "status", None) or resp.getcode()
                    cr = resp.headers.get("Content-Range", "")
                    if req_start > 0 and status != 206 and not cr:
                        raise RuntimeError(f"Server ignored Range header (HTTP {status})")

                    while True:
                        if is_cancelled and is_cancelled():
                            raise InterruptedError("cancelled")
                        while is_paused and is_paused():
                            if is_cancelled and is_cancelled():
                                raise InterruptedError("cancelled")
                            time.sleep(0.15)

                        to_read = chunk_size
                        if has_end:
                            rem = total_body - written
                            if rem <= 0:
                                break
                            to_read = min(chunk_size, rem)

                        buf = resp.read(to_read)
                        if not buf:
                            break
                        fh.write(buf)
                        written += len(buf)
                        retries = 0

                        if on_progress:
                            elapsed = max(0.05, time.monotonic() - t0)
                            speed_bps = written / elapsed
                            on_progress(written, total_body, speed_bps)

                if not has_end:
                    break
            except InterruptedError:
                raise
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 410):
                    raise RangeHttpAuthError(exc.code, f"HTTP Error {exc.code}: {exc.reason}") from exc
                retries += 1
                if retries > max_retries:
                    raise
                time.sleep(0.4 * retries)
            except (urllib.error.URLError, TimeoutError, OSError):
                retries += 1
                if retries > max_retries:
                    raise
                time.sleep(0.4 * retries)

        if has_end and written < total_body:
            return False

    return True


def download_segment_to_file(
    url: str,
    headers: Optional[dict[str, str]],
    seg_range: SegmentRange,
    out_path: Path,
    on_progress: Optional[Callable[[int, int, float], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    is_paused: Optional[Callable[[], bool]] = None,
    chunk_size: int = 524288,
    timeout: float = 20.0,
    workers: int = 6,
    proxy: Optional[str] = None,
) -> bool:
    """Write patched_header then fetch HTTP [seg_start .. seg_end-1] (multi-range when > 512 KiB)."""
    has_end = seg_range.seg_end > seg_range.seg_start
    total_body = (seg_range.seg_end - seg_range.seg_start) if has_end else 0
    if (not has_end) or total_body <= (512 << 10) or workers <= 1:
        return _download_segment_single(
            url=url,
            headers=headers,
            seg_range=seg_range,
            out_path=out_path,
            on_progress=on_progress,
            is_cancelled=is_cancelled,
            is_paused=is_paused,
            chunk_size=chunk_size,
            timeout=timeout,
            proxy=proxy,
        )

    eff_workers = min(8, max(2, min(workers, total_body // (512 << 10))))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    hdr_len = len(seg_range.patched_header)
    with open(out_path, "wb") as fh:
        fh.write(seg_range.patched_header)
        fh.truncate(hdr_len + total_body)

    span = total_body // eff_workers
    slices = [
        (i * span, (total_body - 1) if i == eff_workers - 1 else ((i + 1) * span - 1))
        for i in range(eff_workers)
    ]

    write_lock = threading.Lock()
    written_total = [0]
    t0 = time.monotonic()

    def _fetch_slice(rel_start: int, rel_end: int) -> None:
        slice_written = 0
        slice_len = rel_end - rel_start + 1
        retries = 0
        max_retries = 3
        with open(out_path, "r+b") as wf:
            while slice_written < slice_len:
                if is_cancelled and is_cancelled():
                    raise InterruptedError("cancelled")
                while is_paused and is_paused():
                    if is_cancelled and is_cancelled():
                        raise InterruptedError("cancelled")
                    time.sleep(0.15)

                req_start = seg_range.seg_start + rel_start + slice_written
                req_end = seg_range.seg_start + rel_end
                req = urllib.request.Request(
                    url,
                    headers=_build_range_headers(headers, req_start, req_end),
                    method="GET",
                )
                try:
                    with _open_range_url(req, proxy=proxy, timeout=timeout) as resp:
                        status = getattr(resp, "status", None) or resp.getcode()
                        cr = resp.headers.get("Content-Range", "")
                        if req_start > 0 and status != 206 and not cr:
                            raise RuntimeError(f"Server ignored Range header (HTTP {status})")

                        wf.seek(hdr_len + rel_start + slice_written)
                        while slice_written < slice_len:
                            if is_cancelled and is_cancelled():
                                raise InterruptedError("cancelled")
                            while is_paused and is_paused():
                                if is_cancelled and is_cancelled():
                                    raise InterruptedError("cancelled")
                                time.sleep(0.15)

                            rem = slice_len - slice_written
                            buf = resp.read(min(chunk_size, rem))
                            if not buf:
                                break
                            wf.write(buf)
                            blen = len(buf)
                            slice_written += blen
                            retries = 0
                            with write_lock:
                                written_total[0] += blen
                                cur_written = written_total[0]
                            if on_progress:
                                elapsed = max(0.05, time.monotonic() - t0)
                                on_progress(cur_written, total_body, cur_written / elapsed)
                except InterruptedError:
                    raise
                except urllib.error.HTTPError as exc:
                    if exc.code in (401, 403, 410):
                        raise RangeHttpAuthError(exc.code, f"HTTP Error {exc.code}: {exc.reason}") from exc
                    retries += 1
                    if retries > max_retries:
                        raise
                    time.sleep(0.4 * retries)
                except (urllib.error.URLError, TimeoutError, OSError):
                    retries += 1
                    if retries > max_retries:
                        raise
                    time.sleep(0.4 * retries)

    with ThreadPoolExecutor(max_workers=eff_workers) as pool:
        futs = [pool.submit(_fetch_slice, rs, re_) for rs, re_ in slices]
        try:
            for fut in as_completed(futs):
                fut.result()
        except Exception:
            for fut in futs:
                fut.cancel()
            raise

    return written_total[0] >= total_body
