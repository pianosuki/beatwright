# 0009: Connected paths use a separate timeline format

## Context

A projected line can taper to a point, pass behind a face or change opacity at a
joint. Splitting it into image sprites loses the shared vertices and depth
information the renderer needs.

## Decision

Keep [sprite timelines](0003-image-only-timelines.md) for images and baked text.
Capture connected paths as ordered samples at frame times and authored anchors.
The Rust renderer draws the most recent sample at or before the requested time.
It uses the output resolution to rasterize the geometry.

## Consequences

- Preview can inspect a sample on demand. Video can render the same sample at a
  different resolution without scaling a bitmap.
- Raising the export frame rate repeats samples between capture times. Capture
  more often to add motion detail.
- For osu! delivery, author a sprite version of the shot. The exporter cannot
  infer which lines may be simplified or hidden to fit a budget.

See [connected path timelines](../spatial.md#connected-path-timelines) for the
sample format and depth rules.
