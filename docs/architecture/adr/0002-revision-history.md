# 0002: History is a bounded record diff

## Context

Undo and redo need to survive a reload and work across processes. A full
snapshot per edit stores the entire project again.

## Decision

Each entry stores changed records by ID, the state hashes before and after the
edit, and the operation kind. History has limits on entry count and bytes.

## Consequences

- Storing only changed records saves space. Undo and redo require the current
  state hash to match the entry and reject a stale inverse.
- The first write to a project with full-snapshot history normalizes the
  history. The editor shows a preparing status during that write.
