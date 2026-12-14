# 0007: A registered timeline wins

## Context

A project can contain both scene modules and a compiled timeline. Preview, video
and osu! delivery need to select the same source when they disagree.

## Decision

Preview, video and osu! delivery select the registered compiled timeline when
one exists. The project that authored the timeline also delivers it. The
timeline record stores the project revision that produced it.

## Consequences

- A lyric edit can make the timeline stale until `timeline compile` runs. The
  editor reports the stale registration, and it remains the selected source.
- If the target cannot use the registered format, delivery reports the
  incompatibility. For example, osu! cannot export a
  [connected path timeline](0009-connected-paths.md) directly.
- Removing the timeline record selects the scene build again.
