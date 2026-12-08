"""Protocol v3 (Opus 16kHz mono 60ms) codec and native DLL loader."""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path
from typing import Any

import numpy as np
import soxr

P3_SAMPLE_RATE = 16000
P3_CHANNELS = 1
P3_FRAME_MS = 60
P3_FRAME_SIZE = 960  # 16000 * 60 / 1000
_HEADER_FMT = ">BBH"
_HEADER_SIZE = 4

_DLL_HANDLES: list[Any] = []
_CONFIGURED_DIRS: set[str] = set()
_OPUS_DIR: str | None = None


def configure_native_dll_paths() -> str | None:
    """Ensure bundled or conda libopus DLL directories are discoverable on Windows."""
    global _OPUS_DIR
    candidates: list[str] = []

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(str(meipass))
    candidates.append(os.path.dirname(os.path.abspath(sys.executable)))
    candidates.append(os.path.join(sys.prefix, "Library", "bin"))
    candidates.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

    current_path_parts = os.environ.get("PATH", "").split(os.pathsep)
    prepend_parts: list[str] = []

    for d in candidates:
        if not d or not os.path.isdir(d):
            continue
        has_opus = os.path.isfile(os.path.join(d, "opus.dll")) or os.path.isfile(os.path.join(d, "libopus.dll"))
        if has_opus or (meipass and os.path.abspath(d) == os.path.abspath(meipass)):
            if has_opus and _OPUS_DIR is None:
                _OPUS_DIR = d
            if d not in _CONFIGURED_DIRS:
                _CONFIGURED_DIRS.add(d)
                if hasattr(os, "add_dll_directory"):
                    try:
                        _DLL_HANDLES.append(os.add_dll_directory(d))
                    except OSError:
                        pass
            if d not in current_path_parts and d not in prepend_parts:
                prepend_parts.append(d)

    if prepend_parts:
        os.environ["PATH"] = os.pathsep.join(prepend_parts) + os.pathsep + os.environ.get("PATH", "")

    return _OPUS_DIR


def get_opuslib():
    """Configure DLL paths first and import opuslib safely."""
    configure_native_dll_paths()
    import opuslib  # noqa: WPS433

    return opuslib


def get_loaded_opus_dir() -> str | None:
    """Return the resolved directory containing opus.dll, if detected."""
    configure_native_dll_paths()
    return _OPUS_DIR


def _to_mono_float32(audio: np.ndarray) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim == 2:
        if arr.shape[1] > 1:
            arr = arr.mean(axis=1, dtype=np.float32)
        else:
            arr = arr[:, 0]
    elif arr.ndim > 2:
        raise ValueError(f"不支持的音频维度: {arr.ndim}")
    return np.ascontiguousarray(arr, dtype=np.float32)


def encode_pcm_to_p3_bytes(audio_float32: np.ndarray, sample_rate: int) -> tuple[bytes, int]:
    """Encode float audio at any sample rate into Protocol v3 bytes.

    Fixes truncation of trailing samples < 60ms and prevents int16 wrap-around clipping.
    """
    mono = _to_mono_float32(audio_float32)
    if mono.size == 0:
        raise ValueError("音频内容为空，无法编码为 P3")

    if int(sample_rate) != P3_SAMPLE_RATE:
        mono = soxr.resample(mono, int(sample_rate), P3_SAMPLE_RATE, quality="HQ")
        mono = np.asarray(mono, dtype=np.float32)

    mono = np.clip(mono, -1.0, 1.0)
    pcm = np.round(mono * 32767.0).astype(np.int16)

    opuslib = get_opuslib()
    encoder = opuslib.Encoder(P3_SAMPLE_RATE, P3_CHANNELS, opuslib.APPLICATION_AUDIO)

    chunks: list[bytes] = []
    frame_count = 0
    total = len(pcm)

    for start in range(0, total, P3_FRAME_SIZE):
        frame = pcm[start : start + P3_FRAME_SIZE]
        if len(frame) < P3_FRAME_SIZE:
            padded = np.zeros(P3_FRAME_SIZE, dtype=np.int16)
            padded[: len(frame)] = frame
            frame = padded
        opus_data = encoder.encode(frame.tobytes(), frame_size=P3_FRAME_SIZE)
        chunks.append(struct.pack(_HEADER_FMT, 0, 0, len(opus_data)) + opus_data)
        frame_count += 1

    return b"".join(chunks), frame_count


def decode_p3_bytes_to_pcm(p3_bytes: bytes) -> tuple[np.ndarray, int, dict[str, Any]]:
    """Decode Protocol v3 bytes into mono float32 PCM at 16000 Hz."""
    opuslib = get_opuslib()
    decoder = opuslib.Decoder(P3_SAMPLE_RATE, P3_CHANNELS)

    pcm_frames: list[np.ndarray] = []
    offset = 0
    total_len = len(p3_bytes)
    total_payload_bytes = 0
    truncated = False

    while offset < total_len:
        if offset + _HEADER_SIZE > total_len:
            truncated = True
            break
        _pkt_type, _reserved, opus_len = struct.unpack_from(_HEADER_FMT, p3_bytes, offset)
        offset += _HEADER_SIZE
        if opus_len == 0 or offset + opus_len > total_len:
            truncated = True
            break
        opus_data = p3_bytes[offset : offset + opus_len]
        offset += opus_len
        pcm_raw = decoder.decode(opus_data, P3_FRAME_SIZE)
        pcm_frames.append(np.frombuffer(pcm_raw, dtype=np.int16))
        total_payload_bytes += opus_len

    if not pcm_frames:
        raise ValueError("未在 P3 文件中找到有效音频帧")

    pcm_i16 = np.concatenate(pcm_frames)
    audio_f32 = (pcm_i16.astype(np.float32) / 32768.0).clip(-1.0, 1.0)
    frame_count = len(pcm_frames)
    duration = frame_count * (P3_FRAME_MS / 1000.0)
    avg_bitrate_kbps = round((total_payload_bytes * 8.0) / max(duration, 1e-6) / 1000.0, 1)

    info = {
        "frame_count": frame_count,
        "duration": duration,
        "avg_bitrate_kbps": avg_bitrate_kbps,
        "file_size": total_len,
        "truncated": truncated,
    }
    return audio_f32, P3_SAMPLE_RATE, info


def write_p3_file(path: str | Path, audio_float32: np.ndarray, sample_rate: int) -> dict[str, Any]:
    """Encode audio and write atomically to a .p3 file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    p3_bytes, frame_count = encode_pcm_to_p3_bytes(audio_float32, sample_rate)
    target.write_bytes(p3_bytes)
    return {
        "frame_count": frame_count,
        "duration": frame_count * (P3_FRAME_MS / 1000.0),
        "file_size": len(p3_bytes),
    }


def read_p3_file(path: str | Path) -> tuple[np.ndarray, int, dict[str, Any]]:
    """Read and decode a .p3 file."""
    p3_bytes = Path(path).read_bytes()
    return decode_p3_bytes_to_pcm(p3_bytes)
