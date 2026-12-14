"""Generate fixed and stored DEFLATE fixtures with an independent RFC 1951 writer.

Run manually to reproduce the PNGs, filtered bytes and RGBA oracles. For the
invalid early back-reference, the oracle treats unavailable history as zeros.
"""

import hashlib
import json
import struct
import zlib
from pathlib import Path
from typing import Self

HERE = Path(__file__).resolve().parent


class Bits:
    """Write the bits for one fixed or stored DEFLATE stream."""

    def __init__(self: Self) -> None:
        self.bits: list[int] = []

    def put(self: Self, value: int, count: int) -> None:
        """Append ordinary DEFLATE fields least-significant bit first."""
        self.bits.extend((value >> i) & 1 for i in range(count))

    def code(self: Self, value: int, count: int) -> None:
        """Append a Huffman code most-significant bit first."""
        self.bits.extend((value >> i) & 1 for i in reversed(range(count)))

    def symbol(self: Self, value: int) -> None:
        """Encode a literal, length symbol, or end marker using the fixed tree."""
        if value <= 143:
            self.code(0x30 + value, 8)
        elif value <= 255:
            self.code(0x190 + value - 144, 9)
        elif value <= 279:
            self.code(value - 256, 7)
        else:
            self.code(0xC0 + value - 280, 8)

    def match(self: Self, length: int, distance: int) -> None:
        """Encode a back-reference in the fixed length and distance trees."""
        length_base = [
            3,
            4,
            5,
            6,
            7,
            8,
            9,
            10,
            11,
            13,
            15,
            17,
            19,
            23,
            27,
            31,
            35,
            43,
            51,
            59,
            67,
            83,
            99,
            115,
            131,
            163,
            195,
            227,
            258,
        ]
        length_extra = [
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            1,
            1,
            1,
            1,
            2,
            2,
            2,
            2,
            3,
            3,
            3,
            3,
            4,
            4,
            4,
            4,
            5,
            5,
            5,
            5,
            0,
        ]
        distance_base = [
            1,
            2,
            3,
            4,
            5,
            7,
            9,
            13,
            17,
            25,
            33,
            49,
            65,
            97,
            129,
            193,
            257,
            385,
            513,
            769,
            1025,
            1537,
            2049,
            3073,
            4097,
            6145,
            8193,
            12289,
            16385,
            24577,
        ]
        distance_extra = [
            0,
            0,
            0,
            0,
            1,
            1,
            2,
            2,
            3,
            3,
            4,
            4,
            5,
            5,
            6,
            6,
            7,
            7,
            8,
            8,
            9,
            9,
            10,
            10,
            11,
            11,
            12,
            12,
            13,
            13,
        ]
        i = max(i for i, base in enumerate(length_base) if base <= length)
        self.symbol(257 + i)
        self.put(length - length_base[i], length_extra[i])
        i = max(i for i, base in enumerate(distance_base) if base <= distance)
        self.code(i, 5)
        self.put(distance - distance_base[i], distance_extra[i])

    def bytes(self: Self) -> bytes:
        """Pack the stream into bytes, padding the last byte with zeros."""
        return bytes(
            sum(bit << j for j, bit in enumerate(self.bits[i : i + 8]))
            for i in range(0, len(self.bits), 8)
        )


def chunk(name: bytes, payload: bytes) -> bytes:
    """Wrap PNG chunk data with its length and CRC."""
    data = name + payload
    return struct.pack(">I", len(payload)) + data + struct.pack(">I", zlib.crc32(data))


def fixture(
    name: str,
    width: int,
    prefix: bytes,
    length: int,
    distance: int,
    tail: bytes = b"",
    cinfo: int = 7,
    stored: bool = False,
    valid: bool = True,
) -> dict[str, str | int | bool]:
    """Write a PNG and its independent decode oracles for one back-reference."""
    # The expected stream is assembled from the declared literal prefix and
    # an explicit byte-by-byte match oracle, independent of a decompressor.
    filtered = bytearray(prefix)
    for _ in range(length):
        filtered.append(filtered[-distance] if distance <= len(filtered) else 0)
    filtered.extend(tail)
    assert len(filtered) == 1 + 3 * width and filtered[0] == 0
    b = Bits()
    if stored:
        # Nonfinal stored block. Header is 000 and then byte alignment.
        b.put(0, 8)
        size = len(prefix)
        for value in struct.pack("<HH", size, size ^ 0xFFFF) + prefix:
            b.put(value, 8)
    b.put(3, 3)  # BFINAL=1, BTYPE=fixed
    if not stored:
        for value in prefix:
            b.symbol(value)
    b.match(length, distance)
    for value in tail:
        b.symbol(value)
    b.symbol(256)
    cmf = (cinfo << 4) | 8
    flg = (-cmf * 256) % 31  # FDICT=0
    compressed = bytes([cmf, flg]) + b.bytes() + struct.pack(">I", zlib.adler32(filtered))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", compressed)
        + chunk(b"IEND", b"")
    )
    rgba = bytearray()
    for i in range(1, len(filtered), 3):
        rgba.extend(filtered[i : i + 3])
        rgba.append(255)
    if valid:
        assert zlib.decompress(compressed) == filtered
    outputs: list[tuple[str, bytes | bytearray]] = [
        ("png", png),
        ("filtered", filtered),
        ("rgba", rgba),
        ("zlib", compressed),
    ]
    for suffix, data in outputs:
        (HERE / f"{name}.{suffix}").write_bytes(data)
    return {
        "name": name,
        "valid": valid,
        "width": width,
        "literal_prefix": len(prefix),
        "match_length": length,
        "match_distance": distance,
        "declared_window": 1 << (cinfo + 8),
        "stored_prefix": stored,
        "png_sha256": hashlib.sha256(png).hexdigest(),
        "rgba_sha256": hashlib.sha256(rgba).hexdigest(),
    }


cases = [
    fixture("before_history", 1, b"", 4, 1, valid=False),
    fixture("before_history_fast", 1000, b"", 4, 1, tail=bytes(2997), valid=False),
    fixture(
        "over_window",
        110,
        bytes([0]) + bytes((i * 7) % 256 for i in range(1, 300)),
        31,
        257,
        cinfo=0,
        valid=False,
    ),
    fixture(
        "over_window_fast",
        1110,
        bytes([0]) + bytes((i * 7) % 256 for i in range(1, 300)),
        31,
        257,
        tail=bytes(3000),
        cinfo=0,
        valid=False,
    ),
    fixture(
        "small_window_fast",
        1110,
        bytes([0]) + bytes((i * 7) % 256 for i in range(1, 300)),
        31,
        256,
        tail=bytes(3000),
        cinfo=0,
    ),
    fixture(
        "small_window",
        110,
        bytes([0]) + bytes((i * 7) % 256 for i in range(1, 300)),
        31,
        256,
        cinfo=0,
    ),
    fixture(
        "dictionary_wrap",
        11000,
        bytes([0]) + bytes(i % 251 for i in range(1, 32768)),
        233,
        32768,
        stored=True,
    ),
]
(HERE / "manifest.json").write_text(json.dumps(cases, indent=2) + "\n")
