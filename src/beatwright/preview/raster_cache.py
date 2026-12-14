"""Retain bounded proof data for the preview app's current raster generation."""

from __future__ import annotations

import struct
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass, replace
from fractions import Fraction
from sys import getsizeof
from threading import Lock
from typing import Self
from weakref import ReferenceType, ref

from beatwright.compiler.registry import PublishedBuild
from beatwright.model.encoding import encoded
from beatwright.runtime import raster_binding as binding
from beatwright.runtime.engine import engine_identity
from beatwright.runtime.raster_adapter import AdapterRefusal, backing_grid, check_profile
from beatwright.runtime.scene import NativeDrawSession

_MAX_ENTRIES = 4
_MAX_BYTES = 1024 * 1024
# Allow for the entry record, ordered map bookkeeping and generation reference.
_ENTRY_OVERHEAD = 256


def _proof_bytes(value: object) -> int:
    size = getsizeof(value)
    if isinstance(value, (tuple, frozenset)):
        return size + sum(_proof_bytes(item) for item in value)
    if is_dataclass(value):
        return size + sum(_proof_bytes(getattr(value, field.name)) for field in fields(value))
    if type(value) is Fraction:
        return size + getsizeof(value.numerator) + getsizeof(value.denominator)
    return size


@dataclass(frozen=True, slots=True)
class _Entry:
    proof: binding.PreparedRasterScene
    sessions: tuple[ReferenceType[NativeDrawSession], ...]
    size: int


class RasterPreparationCache:
    """Reuse raster proofs while their build and evaluator sessions are alive."""

    def __init__(
        self: Self, *, max_entries: int = _MAX_ENTRIES, max_bytes: int = _MAX_BYTES
    ) -> None:
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._lock = Lock()
        self._generation: ReferenceType[PublishedBuild] | None = None
        self._entries: OrderedDict[tuple[object, ...], _Entry] = OrderedDict()
        self._bytes = 0

    def _clear(self: Self) -> None:
        self._entries.clear()
        self._generation = None
        self._bytes = 0

    def clear(self: Self) -> None:
        """Drop cached preparation proofs."""
        with self._lock:
            self._clear()

    def get(
        self: Self,
        acquire: Callable[[], PublishedBuild],
        *,
        backing: tuple[int, int],
        css: tuple[float, float],
        dpr: float,
        profile: str,
    ) -> binding.PreparedRasterScene:
        # Keep only one preparation in flight per app. The server keeps ownership of
        # request threads and the returned build remains leased by that request.
        """Reuse or prepare a raster proof for the current build and backing grid."""
        with self._lock:
            build = acquire()
            if self._generation is None or self._generation() is not build:
                self._clear()
                self._generation = ref(build)
            engine = build._engine_json
            if engine != encoded(engine_identity()):
                self._clear()
                raise AdapterRefusal("published raster engine identity is stale")
            check_profile(profile)
            grid = backing_grid(backing, backing, css=css, dpr=dpr)
            key = (
                build.id,
                engine,
                profile,
                grid.backing,
                struct.pack(">ddd", *grid.css, grid.dpr),
            )
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return replace(
                    entry.proof,
                    _build=build,
                    _sessions=tuple(
                        session for r in entry.sessions if (session := r()) is not None
                    ),
                )

            prepared = binding.prepare_build(
                build, backing_size=backing, css_size=css, dpr=dpr, profile=profile
            )
            # Cache the proof without extending the build or session lifetime.
            proof = replace(prepared, _build=None, _sessions=())
            sessions = tuple(ref(session) for session in prepared._sessions)
            size = (
                _ENTRY_OVERHEAD + _proof_bytes(key) + _proof_bytes(proof) + _proof_bytes(sessions)
            )
            if self._max_entries and size <= self._max_bytes:
                while (
                    len(self._entries) >= self._max_entries or self._bytes + size > self._max_bytes
                ):
                    _, removed = self._entries.popitem(last=False)
                    self._bytes -= removed.size
                self._entries[key] = _Entry(proof, sessions, size)
                self._bytes += size
            return prepared
