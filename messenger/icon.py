import struct
import zlib


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    if length == 0:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
    qx, qy = ax + t * dx, ay + t * dy
    return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5


def _inside_tile(u: float, v: float) -> bool:
    margin, radius = 0.06, 0.18
    if u < margin or v < margin or u > 1 - margin or v > 1 - margin:
        return False
    cx, cy = u, v
    if u < margin + radius:
        cx = margin + radius
    elif u > 1 - margin - radius:
        cx = 1 - margin - radius
    if v < margin + radius:
        cy = margin + radius
    elif v > 1 - margin - radius:
        cy = 1 - margin - radius
    return (u - cx) ** 2 + (v - cy) ** 2 <= radius * radius


def _ink_m(u: float, v: float) -> bool:
    left, right, top, bottom = 0.36, 0.64, 0.35, 0.67
    if not (left <= u <= right and top <= v <= bottom):
        return False
    x = (u - left) / (right - left)
    y = (v - top) / (bottom - top)
    stem = 0.15
    if x <= stem or x >= 1 - stem:
        return True
    return _dist(x, y, stem, 0.02, 0.5, 0.64) < 0.11 or _dist(x, y, 1 - stem, 0.02, 0.5, 0.64) < 0.11


def _rgba(x: int, y: int, size: int) -> bytes:
    u = x / (size - 1)
    v = y / (size - 1)
    if not _inside_tile(u, v):
        return b"\x00\x00\x00\x00"
    red, green, blue = 23, 63, 59
    if (u - 0.5) ** 2 + (v - 0.5) ** 2 <= 0.30 ** 2:
        red, green, blue = 244, 240, 230
        if _ink_m(u, v):
            red, green, blue = 23, 63, 59
    return bytes((red, green, blue, 255))


def png(size: int) -> bytes:
    rows = []
    for y in range(size):
        row = bytearray(b"\x00")
        for x in range(size):
            row += _rgba(x, y, size)
        rows.append(bytes(row))
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    compressed = zlib.compress(b"".join(rows), 9)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")
