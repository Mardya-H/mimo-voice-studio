"""Local speech DSP: WSOLA time-stretch, soxr pitch-shift, gain, and LUFS loudness."""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np
import pyloudnorm as pyln
import soxr
from scipy.signal import correlate


def measure_lufs(audio: np.ndarray, sample_rate: int) -> float | None:
    """Measure integrated ITU-R BS.1770-4 loudness safely, returning None on silence/too short."""
    arr = np.asarray(audio, dtype=np.float64)
    if arr.size == 0:
        return None
    duration = arr.shape[0] / float(sample_rate)
    if duration < 0.10:
        return None
    if float(np.max(np.abs(arr))) < 1e-6:
        return None

    block_size = 0.400 if duration > 0.42 else max(0.05, duration * 0.45)
    try:
        meter = pyln.Meter(int(sample_rate), block_size=block_size)
        val = float(meter.integrated_loudness(arr))
        if not math.isfinite(val):
            return None
        return round(val, 1)
    except Exception:
        return None


def normalize_lufs(
    audio: np.ndarray,
    sample_rate: int,
    target_lufs: float = -16.0,
) -> tuple[np.ndarray, str | None]:
    """Normalize loudness to target LUFS while guarding short clips and silence."""
    arr = np.asarray(audio, dtype=np.float32)
    if arr.size == 0:
        return arr, "音频为空，已跳过响度标准化"

    duration = arr.shape[0] / float(sample_rate)
    if duration <= 0.405:
        return arr, "音频短于 0.4 秒，已自动跳过响度标准化"

    if float(np.max(np.abs(arr))) < 1e-6:
        return arr, "音频为静音，已跳过响度标准化"

    try:
        meter = pyln.Meter(int(sample_rate))
        current = float(meter.integrated_loudness(arr.astype(np.float64)))
    except Exception:
        return arr, "无法测量响度，已跳过响度标准化"

    if not math.isfinite(current):
        return arr, "音频有效响度过低，已跳过响度标准化"

    normalized = pyln.normalize.loudness(arr.astype(np.float64), current, float(target_lufs))
    peak = float(np.max(np.abs(normalized)))
    warning = None
    if peak > 1.0:
        warning = f"响度标准化后峰值超过 0 dBFS ({peak:.2f})，已执行限幅防削波"
    return np.clip(normalized, -1.0, 1.0).astype(np.float32), warning


def wsola_time_stretch(audio: np.ndarray, sample_rate: int, speed: float) -> np.ndarray:
    """Waveform-similarity overlap-add (WSOLA) time-stretching for clean speech cadence.

    speed > 1.0 shortens audio; speed < 1.0 lengthens audio.
    Preserves channel count (1D mono or 2D (N, C)).
    """
    arr = np.asarray(audio, dtype=np.float32)
    rate = float(np.clip(speed, 0.25, 4.0))
    if abs(rate - 1.0) < 1e-4 or arr.size == 0:
        return arr

    was_1d = arr.ndim == 1
    work = arr[:, np.newaxis] if was_1d else arr
    n_samples, n_channels = work.shape

    win_len = max(64, int(round(sample_rate * 0.032)))
    if win_len % 2 != 0:
        win_len += 1
    if n_samples < win_len + 8:
        return arr

    hop_s = win_len // 2
    delta = max(8, int(round(sample_rate * 0.012)))
    window = np.hanning(win_len + 1)[:-1].astype(np.float32)
    win_2d = window[:, np.newaxis]

    guide = work.mean(axis=1) if n_channels > 1 else work[:, 0]
    guide = np.ascontiguousarray(guide, dtype=np.float32)

    # Cumulative squared energy for normalized cross-correlation
    sq = np.concatenate(([0.0], np.cumsum(guide.astype(np.float64) ** 2)))

    out_len = max(win_len, int(round(n_samples / rate)))
    num_frames = max(1, (out_len - win_len) // hop_s + 1)
    total_out = (num_frames - 1) * hop_s + win_len

    out = np.zeros((total_out, n_channels), dtype=np.float32)
    win_sum = np.zeros(total_out, dtype=np.float32)

    # First frame anchored at 0
    out[:win_len] += work[:win_len] * win_2d
    win_sum[:win_len] += window
    prev_src_pos = 0

    for idx in range(1, num_frames):
        out_pos = idx * hop_s
        nominal_src = int(round(out_pos * rate))
        natural_pos = prev_src_pos + hop_s

        # Reference is the natural continuation from previous chosen frame
        if natural_pos + win_len <= n_samples:
            ref = guide[natural_pos : natural_pos + win_len]
        else:
            ref = guide[max(0, n_samples - win_len) : n_samples]

        search_start = max(0, nominal_src - delta)
        search_end = min(n_samples - win_len, nominal_src + delta)

        if search_end <= search_start:
            best_pos = max(0, min(n_samples - win_len, nominal_src))
        else:
            search_seg = guide[search_start : search_end + win_len]
            ref_norm = float(np.linalg.norm(ref))
            if ref_norm < 1e-6 or len(search_seg) < len(ref):
                best_pos = max(0, min(n_samples - win_len, nominal_src))
            else:
                corr = correlate(search_seg, ref, mode="valid", method="auto")
                # Compute window energy at each lag in [search_start .. search_start + len(corr) - 1]
                lags = np.arange(len(corr)) + search_start
                energies = np.sqrt(np.maximum(sq[lags + win_len] - sq[lags], 1e-10))
                ncc = corr / (energies * ref_norm)
                best_offset = int(np.argmax(ncc))
                best_pos = search_start + best_offset

        out[out_pos : out_pos + win_len] += work[best_pos : best_pos + win_len] * win_2d
        win_sum[out_pos : out_pos + win_len] += window
        prev_src_pos = best_pos

    mask = win_sum > 1e-4
    out[mask] /= win_sum[mask, np.newaxis]

    # Trim or keep exact target duration
    target_len = max(1, min(total_out, out_len))
    result = np.clip(out[:target_len], -1.0, 1.0).astype(np.float32)
    return result[:, 0] if was_1d else result


def apply_dsp(
    audio: np.ndarray,
    sample_rate: int,
    speed: float = 1.0,
    pitch_semitones: float = 0.0,
    gain_db: float = 0.0,
    lufs_enabled: bool = False,
    target_lufs: float = -16.0,
) -> tuple[np.ndarray, list[str]]:
    """Apply speed, pitch, gain, and optional LUFS normalization cleanly."""
    y = np.asarray(audio, dtype=np.float32)
    warnings: list[str] = []

    speed = float(np.clip(speed, 0.5, 2.0))
    pitch_semitones = float(np.clip(pitch_semitones, -6.0, 6.0))
    gain_db = float(np.clip(gain_db, -12.0, 12.0))

    if (
        abs(speed - 1.0) < 1e-4
        and abs(pitch_semitones) < 1e-4
        and abs(gain_db) < 1e-4
        and not lufs_enabled
    ):
        return y, warnings

    factor = 2.0 ** (pitch_semitones / 12.0)
    wsola_rate = speed / factor

    if abs(wsola_rate - 1.0) > 1e-4:
        y = wsola_time_stretch(y, int(sample_rate), wsola_rate)

    if abs(pitch_semitones) > 1e-4 and y.size > 0:
        # Resample from (sr * factor) -> sr to shift pitch by factor and scale duration by factor
        y = soxr.resample(y, float(sample_rate) * factor, float(sample_rate), quality="HQ")
        y = np.asarray(y, dtype=np.float32)

    if abs(gain_db) > 1e-4:
        linear_gain = float(10.0 ** (gain_db / 20.0))
        y = y * linear_gain

    if lufs_enabled:
        y, warn = normalize_lufs(y, int(sample_rate), float(target_lufs))
        if warn:
            warnings.append(warn)

    return np.clip(y, -1.0, 1.0).astype(np.float32), warnings


def format_warnings(warnings: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for w in warnings:
        if w and w not in seen:
            seen.append(w)
    return seen
