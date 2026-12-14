# 0005: Preview plays a paged vector track

## Context

Each seek with the exact native sampler requires a round trip and a decode. The
video target produces a delivery file. The preview needs an interactive player
for full-song timelines.

## Decision

The playback build samples a compiled sprite timeline into pages of drawable
quads at a chosen frame rate. Pages default to two seconds. The preview verifies
the track against the timeline digest, draws it with WebGL and prefetches the
next page. The exact sampler is available for inspection without a playback
track.

## Consequences

- Scrubbing and playback read sampled pages without resampling the timeline.
- Rebuild the track when the timeline's content changes. The track is derived
  data for the preview player.
- The Python writer and browser parser test the page format against a shared
  fixture.
