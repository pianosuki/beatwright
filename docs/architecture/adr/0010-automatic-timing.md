# 0010: The alignment worker estimates timing and Beatwright applies the grid

## Context

The models need their own Python environment and large downloads. A change to a
lyric or tempo should let the author reuse the audio analysis.

## Decision

Run the models in an optional local worker. Analyze the recording once, then
match words against the saved scores. The worker returns estimates. Beatwright
fits both ends of each cue to the project beat grid and presents a draft for
review.

## Consequences

- Manual timing works without the models. Automatic timing requires a quantized
  song and an accurate tempo map.
- Changing the recording, model, worker or dependency lock invalidates the saved
  analysis. Editing the lyrics or tempo preserves it.
- The editor checks the recording and project revision again when the author
  applies the draft. A stale draft cannot overwrite newer edits.

See [automatic timing](../lyrics-editor.md#automatic-timing) for the worker
lifecycle and [timing imports](../lyrics-editor.md#timing-imports) for the grid
rules.
