"""Draw the five springs, Wake's river and the collector as delivery sprites."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from film import basin, wake
from film.outlet import CLOSURE
from film.score import DUALITY
from film.space import add, dot, ease, film_pose

from ._current_collector import collector
from ._current_pool import guide_radius, pools, takeoff
from ._current_water import Water, channel, guide_pose
from .project import Plot, screen, view, weight

if TYPE_CHECKING:
    from geomotif.spatial import CameraPose

    from .project import Emit


_SCENE = 3
_END = 105127
_GUIDE_STAR = 32000
_GUIDE_TRAIL = 32001
_GUIDE_SPARKS = 32100

# The motion sheet stores the slider vectors to ten decimal places.
_HEADS = tuple((t, round(x, 10), round(y, 10)) for t, x, y in DUALITY.heads)


def draw(emit: Emit, t: int, *, reed_height: float = 1.0) -> None:
    """Emit scene 3 in visit order.

    The caller assigns ownership to choir visits before the pool transfer.
    Those visits can already use scene 3 track IDs.
    """
    if not basin.TRANSFER <= t < _END:
        return
    join = basin.join_at(t)
    if join is not None and not join.carrying():
        return

    water = Water(t)
    cam = water.cam
    alpha = ease(basin.TRANSFER, 49700, t)
    if join is not None:
        cam = film_pose(join.pool)
        cam = replace(cam, eye=add(cam.eye, wake.MOUTH, -1))
        alpha = 1.0

    plot = Plot(emit, _SCENE, cam, alpha)
    if t < 65200:
        pools(replace(plot, cam=replace(cam, eye=add(cam.eye, wake.MOUTH))), t, join)
    if wake.START <= t < wake.END:
        _guide(emit, guide_pose(t, water.cam), t)
    if t < CLOSURE:
        channel(plot, water, reed_height=reed_height)
    if t > 77950:
        collector(plot, water)


def _guide(emit: Emit, cam: CameraPose, t: int) -> None:
    plot = Plot(emit, _SCENE, cam)
    pool = DUALITY.pool
    head = wake.local(wake.flight(t, pool), t)
    before = head
    gain = ease(wake.START, 63200, t) * ease(wake.ARRIVAL + wake.HISTORY, wake.ARRIVAL, t)
    for j in range(1, wake.SEGMENTS + 1):
        u = j / wake.SEGMENTS
        at = wake.local(wake.flight(max(wake.START, t - wake.HISTORY * u), pool), t)
        gap = add(at, before, -1)
        if dot(gap, gap) > 1e-10:
            width = 3.05 + (0.56 - 3.05) * u
            opacity = 0.9 * (1 - u * u) * (1 - 0.67 * u)
            plot.line(_GUIDE_TRAIL + j - 1, before, at, width, opacity * gain)
        before = at

    for i, note in enumerate(_HEADS):
        birth, _, _ = note
        age = t - birth
        if not 0 <= age < wake.LIFE:
            continue
        tail = wake.local(wake.mote(note, max(birth, t - wake.TAIL), pool), t)
        tip = wake.local(wake.mote(note, t, pool), t)
        gain = wake.brightness(age, 1.0)
        feature = _GUIDE_SPARKS + 3 * i
        plot.line(feature, tail, tip, 1.52, 0.70 * gain)
        tip = view(cam, tip)
        if tip[2] >= 0.16:
            x, y, depth = screen(cam, tip)
            scale = weight(cam.focal, depth)
            halo, core = 28 * scale, (2 * 2.48 / 0.94) * scale
            plot.screen(feature + 1, "mist", x, y, halo, halo, 0, 0.42 * 0.97 * gain)
            plot.screen(feature + 2, "dot", x, y, core, core, 0, 0.97 * gain)

    radius = guide_radius(t)
    plot.star(_GUIDE_STAR, head, radius, takeoff(t) * ease(wake.END, 79700, t))
