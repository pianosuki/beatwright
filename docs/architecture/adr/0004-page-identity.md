# 0004: A page is identified by what it draws

## Context

Wording, fonts and fidelity can change what a page draws without changing its
file mtime or index. The compiler needs to detect these changes to reuse pages
after a lyric edit.

## Decision

The compiler hashes the ordered items, resolved cue wording, fonts, fidelity
classes, target and global ordinal. `timeline/page-inputs.json` maps each input
digest to the verified page digest.

## Consequences

- With all other inputs fixed, a wording edit rebuilds the pages that contain
  the changed cue.
- The compiler uses the previous verified publication for reuse and checks the
  copied bytes by digest during publication.
- A font change invalidates pages that use that font. A change to the shared
  fidelity class table can invalidate pages across the timeline.
