"""Unified audio I/O (WAV, P3, MP3, FLAC, OGG), waveform peaks, and batch file parsing."""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import soxr

from .config import sanitize_filename
from .dsp import measure_lufs, normalize_lufs
from .opus_codec import read_p3_file, write_p3_file

SUPPORTED_FORMATS = ("wav", "p3", "mp3", "flac", "ogg")
MPEG_VALID_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)

_SF_FORMAT_MAP = {
    "wav": ("WAV", "PCM_16"),
    "mp3": ("MP3", "MPEG_LAYER_III"),
    "flac": ("FLAC", "PCM_16"),
    "ogg": ("OGG", "VORBIS"),
}


def read_audio(path: str | Path) -> tuple[np.ndarray, int, dict[str, Any]]:
    """Read any supported audio file (including .p3) into float32 numpy array + metadata."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"文件不存在: {p}")

    ext = p.suffix.lower().lstrip(".")
    file_size = p.stat().st_size

    if ext == "p3":
        audio, sr, p3_info = read_p3_file(p)
        lufs = measure_lufs(audio, sr)
        meta = {
            "format": "p3",
            "sample_rate": sr,
            "channels": 1,
            "frames": int(audio.shape[0]),
            "duration": round(float(p3_info["duration"]), 3),
            "file_size": file_size,
            "lufs": lufs,
            "frame_count": p3_info["frame_count"],
            "avg_bitrate_kbps": p3_info["avg_bitrate_kbps"],
            "truncated": p3_info["truncated"],
        }
        return audio, sr, meta

    audio, sr = sf.read(str(p), dtype="float32", always_2d=False)
    arr = np.asarray(audio, dtype=np.float32)
    channels = 1 if arr.ndim == 1 else int(arr.shape[1])
    frames = int(arr.shape[0])
    duration = frames / float(sr) if sr else 0.0
    lufs = measure_lufs(arr, int(sr))
    meta = {
        "format": ext or "unknown",
        "sample_rate": int(sr),
        "channels": channels,
        "frames": frames,
        "duration": round(duration, 3),
        "file_size": file_size,
        "lufs": lufs,
    }
    return arr, int(sr), meta


def read_wav_bytes(wav_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decode in-memory WAV bytes into float32 array and sample rate."""
    audio, sr = sf.read(io.BytesIO(wav_bytes), dtype="float32", always_2d=False)
    return np.asarray(audio, dtype=np.float32), int(sr)


def encode_wav_bytes(audio: np.ndarray, sample_rate: int) -> bytes:
    """Encode float32 array into PCM_16 WAV bytes in memory."""
    buf = io.BytesIO()
    clipped = np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0)
    sf.write(buf, clipped, int(sample_rate), format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _convert_channels(audio: np.ndarray, target_channels: int | None) -> np.ndarray:
    if not target_channels or target_channels not in (1, 2):
        return audio
    arr = np.asarray(audio, dtype=np.float32)
    if target_channels == 1:
        if arr.ndim == 2:
            return arr.mean(axis=1, dtype=np.float32) if arr.shape[1] > 1 else arr[:, 0]
        return arr
    # target_channels == 2
    if arr.ndim == 1:
        return np.column_stack([arr, arr]).astype(np.float32)
    if arr.shape[1] == 1:
        return np.column_stack([arr[:, 0], arr[:, 0]]).astype(np.float32)
    if arr.shape[1] > 2:
        return arr[:, :2].astype(np.float32)
    return arr


def write_audio(
    path: str | Path,
    audio: np.ndarray,
    sample_rate: int,
    fmt: str,
    target_sr: int | None = None,
    target_channels: int | None = None,
    lufs_enabled: bool = False,
    target_lufs: float = -16.0,
) -> tuple[Path, list[str]]:
    """Write audio to target format (wav/p3/mp3/flac/ogg) with optional resampling and LUFS."""
    fmt_clean = fmt.lower().lstrip(".")
    if fmt_clean not in SUPPORTED_FORMATS:
        raise ValueError(f"不支持的输出格式: {fmt}")

    target_path = Path(path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    work = np.asarray(audio, dtype=np.float32)
    sr = int(sample_rate)

    if lufs_enabled:
        work, warn = normalize_lufs(work, sr, float(target_lufs))
        if warn:
            warnings.append(warn)

    if fmt_clean == "p3":
        write_p3_file(target_path, work, sr)
        return target_path, warnings

    work = _convert_channels(work, target_channels)

    desired_sr = int(target_sr) if target_sr else sr
    if desired_sr != sr:
        work = np.asarray(soxr.resample(work, sr, desired_sr, quality="HQ"), dtype=np.float32)
        sr = desired_sr

    if fmt_clean == "mp3" and sr not in MPEG_VALID_RATES:
        snapped_sr = min(MPEG_VALID_RATES, key=lambda r: abs(r - sr))
        work = np.asarray(soxr.resample(work, sr, snapped_sr, quality="HQ"), dtype=np.float32)
        warnings.append(f"MP3 不支持 {sr} Hz，已自动重采样为 {snapped_sr} Hz")
        sr = snapped_sr

    sf_fmt, subtype = _SF_FORMAT_MAP[fmt_clean]
    work = np.clip(work, -1.0, 1.0)
    sf.write(str(target_path), work, sr, format=sf_fmt, subtype=subtype)
    return target_path, warnings


def extract_waveform_peaks(audio: np.ndarray, num_bars: int = 96) -> list[float]:
    """Compute normalized bar amplitudes in [0.06, 1.0] for waveform visualization."""
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim == 2:
        arr = arr.mean(axis=1, dtype=np.float32)
    n = arr.shape[0]
    if n == 0:
        return [0.06] * num_bars

    abs_arr = np.abs(arr)
    global_max = float(np.max(abs_arr))
    if global_max < 1e-6:
        return [0.06] * num_bars

    peaks: list[float] = []
    edges = np.linspace(0, n, num_bars + 1, dtype=int)
    for i in range(num_bars):
        s, e = int(edges[i]), int(edges[i + 1])
        if e <= s:
            s = min(s, n - 1)
            e = s + 1
        chunk = abs_arr[s:e]
        rms = float(np.sqrt(np.mean(chunk * chunk)))
        pk = float(np.max(chunk))
        val = (0.55 * pk + 0.45 * rms) / global_max
        peaks.append(round(max(0.06, min(1.0, val)), 4))
    return peaks


def _decode_text_bytes(content_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return content_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return content_bytes.decode("utf-8", errors="replace")


def parse_batch_file(content_bytes: bytes, filename: str) -> list[dict[str, str]]:
    """Parse .txt, .csv, or .json into normalized [{filename, text}, ...] items."""
    text = _decode_text_bytes(content_bytes)
    ext = os.path.splitext(filename or "")[1].lower()
    items: list[dict[str, str]] = []

    if ext == ".json":
        data = json.loads(text)
        if isinstance(data, dict):
            for idx, (k, v) in enumerate(data.items(), start=1):
                t = str(v or "").strip()
                if t:
                    items.append({"filename": sanitize_filename(str(k), f"clip_{idx:03d}"), "text": t})
        elif isinstance(data, list):
            for idx, entry in enumerate(data, start=1):
                if isinstance(entry, str):
                    t = entry.strip()
                    if t:
                        items.append({"filename": f"clip_{idx:03d}", "text": t})
                elif isinstance(entry, dict):
                    t = str(entry.get("text") or entry.get("content") or "").strip()
                    fn = str(entry.get("filename") or entry.get("name") or f"clip_{idx:03d}")
                    if t:
                        items.append({"filename": sanitize_filename(fn, f"clip_{idx:03d}"), "text": t})
        return items

    if ext == ".csv":
        reader = csv.reader(io.StringIO(text))
        rows = [r for r in reader if r and any(c.strip() for c in r)]
        for idx, row in enumerate(rows, start=1):
            if idx == 1 and len(row) >= 2:
                h0 = row[0].strip().lower()
                h1 = row[1].strip().lower()
                if h0 in {"filename", "name", "file", "文件名"} and h1 in {"text", "content", "文本", "内容"}:
                    continue
            if len(row) >= 2:
                fn_raw, body = row[0].strip(), ",".join(row[1:]).strip()
                if body:
                    items.append({"filename": sanitize_filename(fn_raw, f"clip_{len(items)+1:03d}"), "text": body})
            elif len(row) == 1 and row[0].strip():
                items.append({"filename": f"clip_{len(items)+1:03d}", "text": row[0].strip()})
        return items

    # .txt or fallback line parser
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        fn_part = ""
        body_part = line
        if "|" in line:
            fn_part, body_part = line.split("|", 1)
        elif "\t" in line:
            fn_part, body_part = line.split("\t", 1)
        elif "," in line:
            left, right = line.split(",", 1)
            # Only treat left as filename if it looks like a short token without spaces/CJK sentence punctuation
            if 0 < len(left.strip()) <= 48 and not any(ch in left for ch in " 。！？!?，、"):
                fn_part, body_part = left, right
        body_clean = body_part.strip()
        if not body_clean:
            continue
        fallback = f"clip_{len(items)+1:03d}"
        fn_clean = sanitize_filename(fn_part, fallback) if fn_part.strip() else fallback
        items.append({"filename": fn_clean, "text": body_clean})

    return items
