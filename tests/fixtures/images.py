"""Image files the preview tests archive as a run's outputs."""

from __future__ import annotations

import struct

from wfc import layout


def tiff_header(width: int, height: int) -> bytes:
    """A little-endian TIFF whose one IFD claims an 8-bit grayscale image and holds no pixels.

    Its strip offset points past the end of the file: there is nothing to decode.

    Args:
        width: The width the header claims.
        height: The height the header claims.

    Returns:
        The file's bytes (about 120).
    """
    entries = [
        (256, 4, width), (257, 4, height), (258, 3, 8), (259, 3, 1), (262, 3, 1),
        (273, 4, 10_000_000), (277, 3, 1), (278, 4, height), (279, 4, width * height),
    ]
    out = b"II*\x00" + struct.pack("<IH", 8, len(entries))
    for tag, kind, value in entries:
        out += (struct.pack("<HHIHH", tag, kind, 1, value, 0) if kind == 3
                else struct.pack("<HHII", tag, kind, 1, value))
    return out + struct.pack("<I", 0)


def set_previews(root, text: str) -> None:
    """Append a ``[previews]`` table holding *text* to the project's config.

    Args:
        root: The project root.
        text: The table's lines, e.g. ``"memory_mb = 64\\n"``.
    """
    marker = layout.marker_path(root)
    marker.write_text(marker.read_text(encoding="utf-8") + "\n[previews]\n" + text,
                      encoding="utf-8")
