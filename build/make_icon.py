"""Generate a crisp Scheme A acoustic bar app icon (.ico) using pure Python stdlib."""

from __future__ import annotations

from pathlib import Path
import struct
import zlib


def _blend_pixel(buf: bytearray, size: int, x: int, y: int, r: int, g: int, b: int, a: float) -> None:
    if not (0 <= x < size and 0 <= y < size) or a <= 0.0:
        return
    idx = (y * size + x) * 4
    inv = 1.0 - a
    buf[idx] = int(round(buf[idx] * inv + r * a))
    buf[idx + 1] = int(round(buf[idx + 1] * inv + g * a))
    buf[idx + 2] = int(round(buf[idx + 2] * inv + b * a))
    buf[idx + 3] = min(255, int(round(buf[idx + 3] + (255 - buf[idx + 3]) * a)))


def _draw_rounded_rect(buf: bytearray, size: int, x0: float, y0: float, x1: float, y1: float, radius: float, color: tuple[int, int, int]) -> None:
    r, g, b = color
    for y in range(max(0, int(y0) - 1), min(size, int(y1) + 2)):
        for x in range(max(0, int(x0) - 1), min(size, int(x1) + 2)):
            px = x + 0.5
            py = y + 0.5
            cx = min(max(px, x0 + radius), x1 - radius)
            cy = min(max(py, y0 + radius), y1 - radius)
            dx = px - cx
            dy = py - cy
            dist = (dx * dx + dy * dy) ** 0.5 - radius
            alpha = max(0.0, min(1.0, 0.5 - dist))
            _blend_pixel(buf, size, x, y, r, g, b, alpha)


def _render_png(size: int) -> bytes:
    buf = bytearray(size * size * 4)
    s = float(size)

    # Outer dark border rounded square (#1B1A17) + inner warm alabaster card (#F2F0E9)
    pad = s * 0.06
    _draw_rounded_rect(buf, size, pad, pad, s - pad, s - pad, s * 0.22, (27, 26, 23))
    inner_pad = pad + max(1.0, s * 0.035)
    _draw_rounded_rect(buf, size, inner_pad, inner_pad, s - inner_pad, s - inner_pad, s * 0.19, (242, 240, 233))

    # 4 acoustic equalizer bars in signature vermilion (#DC4B22)
    bars = [
        (0.24, 0.38, 0.62),
        (0.40, 0.22, 0.78),
        (0.56, 0.30, 0.70),
        (0.72, 0.41, 0.59),
    ]
    bar_w = s * 0.105
    for cx_rel, top_rel, bot_rel in bars:
        x0 = s * cx_rel - bar_w / 2.0
        x1 = x0 + bar_w
        y0 = s * top_rel
        y1 = s * bot_rel
        _draw_rounded_rect(buf, size, x0, y0, x1, y1, bar_w * 0.48, (220, 75, 34))

    raw_rows = bytearray()
    stride = size * 4
    for y in range(size):
        raw_rows.append(0)  # filter type 0
        raw_rows.extend(buf[y * stride : (y + 1) * stride])

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def build_ico(out_path: Path) -> None:
    sizes = [256, 64, 48, 32, 16]
    images = [_render_png(sz) for sz in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = []
    for sz, png_data in zip(sizes, images):
        w_byte = 0 if sz >= 256 else sz
        entries.append(struct.pack("<BBBBHHII", w_byte, w_byte, 0, 0, 1, 32, len(png_data), offset))
        offset += len(png_data)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(header + b"".join(entries) + b"".join(images))


if __name__ == "__main__":
    build_ico(Path(__file__).resolve().parent / "app.ico")
    print("Generated app.ico")
