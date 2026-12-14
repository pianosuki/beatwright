"""Shared binary layout of the sampled browser playback pages."""

from __future__ import annotations

import struct

SCHEMA = "beatwright.playback.v1"
PAGE_MAGIC = b"BWPB"
PAGE_VERSION = 1
PAGE_HEADER = struct.Struct("<4sHIHHIH")
FRAME_HEADER = struct.Struct("<H")
DRAWABLE = struct.Struct("<H6f2ff4B")
