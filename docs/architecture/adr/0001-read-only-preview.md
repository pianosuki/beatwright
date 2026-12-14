# 0001: The preview is read-only

## Context

The preview compiles project Python and displays the result. Adding authoring to
the player would require it to manage both project records and scene source
edits and decide which version to compile.

## Decision

`beatwright preview` displays compiled work. Scene authors edit Python files,
and the separate lyric editor changes project data. The preview has no authoring
controls or project edit routes.

## Consequences

- A failed build leaves the last successful generation available.
- You can time lyrics while previewing. The scene preview watches project inputs
  and rebuilds after they change. A registered timeline needs a recompile when
  its inputs change.
- Editing features use a separate interface with revisioned writes, as the lyric
  editor does.
